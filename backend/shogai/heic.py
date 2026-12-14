"""HEIC / HEIF photos become PNG before they go to an AI model, using the Rust heic2png tool.

The tool lives in heic2png/ at the repository root (`cargo build --release` there); the Docker image
ships it in /usr/local/bin and the macOS app in its own bin/ folder, which is used first. SHOGAI_HEIC2PNG
points at another copy, or "off" sends HEIC files as they are. When the tool is missing or fails, the original file is sent: qwen and Gemini both read HEIC.
The PNG has no metadata, so the photo's GPS position stays on this machine.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable

from . import config
from .config import Settings

log = logging.getLogger(__name__)

HEIC_TYPES = {"image/heic", "image/heif"}
REPO_BINARY = Path(__file__).resolve().parents[2] / "heic2png" / "target" / "release" / "heic2png"
MAX_SIZE = 2048  # longest side of the PNG in pixels: models scale photos down further anyway
TIMEOUT_S = 120

_warned = False


class HeicError(RuntimeError):
    pass


def _runnable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def converter(settings: Settings) -> Path | None:
    """The heic2png executable to use, or None (turned off, or not built)."""
    configured = settings.heic2png.strip()
    if configured.lower() in {"off", "false", "no", "0"}:
        return None
    if configured:
        path = Path(configured).expanduser()
        if _runnable(path):
            return path
        log.warning("SHOGAI_HEIC2PNG=%s is not an executable file; sending HEIC photos unconverted", configured)
        return None
    bundled = config.bundled_program("heic2png")  # the macOS app's own, linked to the libheif it ships
    if bundled:
        return bundled
    found = shutil.which("heic2png")
    if found:
        return Path(found)
    return REPO_BINARY if _runnable(REPO_BINARY) else None


def _without_paths(text: str, src: Path, dest: Path) -> str:
    """An error message without the photo's path, which names the person (people/<slug>/media/...): it gets logged."""
    return text.replace(str(src), "<photo>").replace(str(dest), "<png>")


async def convert(src: Path, dest: Path, exe: Path, max_size: int = MAX_SIZE) -> None:
    proc = await asyncio.create_subprocess_exec(
        str(exe), str(src), str(dest), "--max-size", str(max_size),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise HeicError(f"no result after {TIMEOUT_S} s") from None
    if proc.returncode != 0:
        raise HeicError(_without_paths(err.decode("utf-8", "replace").strip(), src, dest)
                        or f"exit code {proc.returncode}")
    if not dest.is_file() or dest.stat().st_size == 0:
        raise HeicError("no PNG written")


def is_heic(name: str) -> bool:
    return name.lower().endswith((".heic", ".heif"))


PREVIEW_SIZE = 1600  # longest side of a browser preview
_preview_locks: dict[Path, asyncio.Lock] = {}


def _pillow_convert(src: Path, dest: Path, max_size: int) -> None:
    """Fallback when heic2png is not built: pi-heif decodes HEIC too, just more slowly."""
    from PIL import Image, ImageOps

    from . import photo_meta  # noqa: F401 — registers the HEIF opener with Pillow

    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        im.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        im.save(dest, "PNG")


async def preview(src: Path, cache_dir: Path, settings: Settings) -> Path:
    """A PNG copy of a HEIC / HEIF file for browsers, which mostly cannot show HEIC. Made once and
    kept in cache_dir; made again only when the original is newer. Raises HeicError when it fails."""
    dest = cache_dir / f"{src.name}.png"
    lock = _preview_locks.setdefault(dest, asyncio.Lock())
    async with lock:  # the media tab asks for several at once: convert each file once
        if dest.is_file() and dest.stat().st_mtime >= src.stat().st_mtime:
            return dest
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp")
        try:
            exe = converter(settings)
            if exe:
                await convert(src, tmp, exe, PREVIEW_SIZE)
            else:
                await asyncio.to_thread(_pillow_convert, src, tmp, PREVIEW_SIZE)
            tmp.replace(dest)
        except HeicError:
            raise
        except Exception as exc:  # noqa: BLE001 — a broken file gets the original back, not a 500
            raise HeicError(_without_paths(str(exc), src, tmp)) from exc
        finally:
            tmp.unlink(missing_ok=True)
    return dest


@asynccontextmanager
async def model_image(
    path: Path,
    mime_type: str,
    settings: Settings,
    status: Callable[[str], Awaitable[None]] | None = None,
) -> AsyncIterator[tuple[Path, str]]:
    """The file to send to a model, as (path, mime type): a temporary PNG for HEIC / HEIF when the
    converter is available, otherwise the file itself."""
    global _warned
    if mime_type not in HEIC_TYPES:
        yield path, mime_type
        return
    exe = converter(settings)
    if exe is None:
        if not _warned and settings.heic2png.strip().lower() not in {"off", "false", "no", "0"}:
            log.warning("heic2png is not built (cargo build --release in heic2png/); sending HEIC photos unconverted")
            _warned = True
        yield path, mime_type
        return
    fd, name = tempfile.mkstemp(prefix="shogai-", suffix=".png")
    os.close(fd)
    dest = Path(name)
    try:
        if status:
            await status("Converting HEIC to PNG…")
        try:
            await convert(path, dest, exe)
        except (HeicError, OSError) as exc:
            log.warning("heic2png could not convert a photo (%s); sending the HEIC file", exc)
            yield path, mime_type
        else:
            yield dest, "image/png"
    finally:
        dest.unlink(missing_ok=True)
