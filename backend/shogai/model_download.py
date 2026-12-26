"""Download the local model in the background, with progress (TSK-009.5).

The download itself stays in ./scripts/local-llm.sh, as the owner decided for TSK-009: the files of a pinned Hugging
Face commit, fetched with curl (which resumes a partial file) and checked against their SHA256 before they are used.
This module runs `local-llm.sh download`, follows its progress through the sizes of the files it writes (the list
comes from `local-llm.sh files`, so sizes and names live in one place), and stops it. The app offers it on its setup
screen and on the Models page; a stopped or failed download resumes where it was. When Hugging Face can't be reached,
the script goes on with SHOGAI_LOCAL_LLM_FALLBACK, a computer that shares the same files (scripts/share-model.sh).

The download runs in a process group of its own, so stopping it also stops curl. It stops with the server and
resumes at the next Download.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .config import PROJECT_DIR, Settings

MARGIN = 200 * 1024 * 1024  # free disk space kept beyond what the download still needs
STOP_WAIT_S = 10
# curl's exit statuses (local-llm.sh exits with curl's when curl fails), in words the user can act on
CONNECTION = {5, 6, 7, 18, 28, 35, 52, 55, 56}


class DownloadError(RuntimeError):
    pass


def _part(path: Path) -> Path:
    return path.with_name(path.name + ".part")


class ModelDownload:
    def __init__(self, settings: Settings, script: Path):
        self.settings = settings
        self.script = script
        self.log_path = settings.data_dir / "logs" / "model-download.log"
        self.proc: subprocess.Popen | None = None
        self.error: str | None = None
        self.started: float | None = None
        self.on_ready: Callable[[], Any] | None = None  # called (in a thread) when a download completes
        self._files: list[tuple[Path, int]] | None = None
        self._lock = threading.Lock()

    def files(self) -> list[tuple[Path, int]]:
        """(path, size in bytes) of every file the local model needs: the model, and its vision projector unless
        SHOGAI_LOCAL_LLM_VISION=off. Empty when SHOGAI_LOCAL_LLM_MODEL names a file of its own."""
        if self._files is None:
            if not self.script.is_file():
                raise DownloadError(f"{self.script.name} is missing.")
            try:
                done = subprocess.run([str(self.script), "files"], capture_output=True, text=True, timeout=30,
                                      cwd=str(PROJECT_DIR), stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as exc:
                raise DownloadError(f"{self.script.name} files failed ({type(exc).__name__}).") from exc
            if done.returncode != 0:
                raise DownloadError(f"{self.script.name} files failed (exit {done.returncode}).")
            files = []
            for line in done.stdout.splitlines():
                size, _, path = line.partition("\t")
                if path and size.isdigit():
                    files.append((Path(path), int(size)))
            self._files = files
        return self._files

    @staticmethod
    def _on_disk(path: Path, size: int) -> int:
        """Bytes of one file already downloaded: all of it, or what the partial file holds."""
        try:
            if path.stat().st_size == size:
                return size
        except OSError:
            pass
        try:
            return min(_part(path).stat().st_size, size)
        except OSError:
            return 0

    def ready(self) -> bool:
        """Every file is there at its full size (local-llm.sh renames a file into place only after its SHA256 check)."""
        try:
            return all(self._on_disk(path, size) == size and path.is_file() for path, size in self.files())
        except DownloadError:
            return False

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def state(self) -> str:
        """ready | downloading | failed | paused (a partial download) | missing | unavailable"""
        try:
            files = self.files()
        except DownloadError:
            return "unavailable"
        if self.running():
            return "downloading"
        if self.ready():
            return "ready"
        if self.error:
            return "failed"
        return "paused" if any(self._on_disk(path, size) for path, size in files) else "missing"

    def status(self) -> dict[str, Any]:
        try:
            files = self.files()
            unavailable = None
        except DownloadError as exc:
            files, unavailable = [], str(exc)
        state = self.state()
        return {
            "state": state,
            "done_bytes": sum(self._on_disk(path, size) for path, size in files),
            "total_bytes": sum(size for _, size in files),
            "files": [path.name for path, _ in files],
            "folder": str(files[0][0].parent) if files else None,
            "error": self.error if state == "failed" else unavailable,
        }

    # ---------------------------------------------------------------- control
    def start(self) -> None:
        """Start (or resume) the download; returns at once. Does nothing while one runs or when all is there."""
        with self._lock:
            if self.running() or self.ready():
                return
            if self.settings.offline:
                raise DownloadError("Offline mode is on (SHOGAI_OFFLINE=1): the local model can't be downloaded. "
                                    "Turn offline mode off to download it.")
            files = self.files()
            missing = sum(size - self._on_disk(path, size) for path, size in files)
            folder = files[0][0].parent if files else None
            if folder is not None:
                folder.mkdir(parents=True, exist_ok=True)
                free = shutil.disk_usage(folder).free
                if free < missing + MARGIN:
                    raise DownloadError(f"Not enough free disk space: the local model needs "
                                        f"{(missing + MARGIN) / 1e6:.0f} MB more, and {free / 1e6:.0f} MB is free.")
            self.error = None
            self.started = time.monotonic()
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log = open(self.log_path, "a", encoding="utf-8")
            log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} download started\n")
            log.flush()
            try:
                self.proc = subprocess.Popen([str(self.script), "download"], stdout=log, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, cwd=str(PROJECT_DIR), process_group=0)
            except OSError:
                log.close()
                raise
            threading.Thread(target=self._finish, args=(self.proc, log), name="model-download", daemon=True).start()

    def _finish(self, proc: subprocess.Popen, log) -> None:
        code = proc.wait()
        log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} download ended (exit {code})\n")
        log.close()
        if proc is not self.proc or code < 0:  # stopped on purpose (a signal): resumable
            return
        if code != 0:
            self.error = self._explain(code)
        elif self.on_ready is not None:
            self.on_ready()

    def _explain(self, code: int) -> str:
        fallback = os.environ.get("SHOGAI_LOCAL_LLM_FALLBACK", "").strip()
        if fallback and (code in CONNECTION or code == 22):
            return (f"The model could be downloaded neither from Hugging Face nor from {urlparse(fallback).netloc}. Check "
                    "the internet connection, then retry: the download continues where it stopped.")
        if code in CONNECTION:
            return ("The connection to Hugging Face failed. Check the internet connection, then retry: the download "
                    "continues where it stopped.")
        if code == 22:
            return "Hugging Face refused the download (an HTTP error). Retry later."
        if code == 23:
            return "Writing the model file failed: is the disk full?"
        lines = [line for line in self._log_lines() if line.strip() and not line.startswith("---")]
        return (lines[-1].strip() if lines else f"The download stopped (exit {code}).").replace("run again", "retry")

    def _log_lines(self) -> list[str]:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
        except OSError:
            return []

    def stop(self) -> None:
        """Stop the download (curl too); what it fetched stays and is resumed by the next start."""
        with self._lock:
            proc = self.proc
            if proc is None or proc.poll() is not None:
                return
            for sig, wait in ((signal.SIGTERM, STOP_WAIT_S), (signal.SIGKILL, 5)):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    return
                try:
                    proc.wait(timeout=wait)
                    return
                except subprocess.TimeoutExpired:
                    continue
