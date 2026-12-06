"""HEIC photos become PNG before they reach a model (the Rust heic2png tool, or a stand-in)."""

from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest
from PIL import ExifTags, Image

from shogai import heic, vision
from shogai.analyzers import analyze_image
from shogai.analyzers.base import Item, SubjectContext

from test_photo_meta import exif_bytes
from test_vision import GOOD, ExplodingGemini, FakeCompletions


async def _noop(_msg: str) -> None:
    pass


def fake_converter(tmp_path, body: str):
    """An executable standing in for heic2png: `fake <in> <out> --max-size N`."""
    script = tmp_path / "fake-heic2png"
    script.write_text(f"#!{sys.executable}\nimport sys\nfrom PIL import Image\n{body}\n")
    script.chmod(0o755)
    return script


WRITES_PNG = 'Image.new("RGB", (20, 10), (0, 128, 255)).save(sys.argv[2], "PNG")'
FAILS = 'print("cannot decode", file=sys.stderr); sys.exit(1)'


@pytest.fixture
def heic_file(tmp_path):
    path = tmp_path / "IMG_0001.HEIC"
    Image.new("RGB", (300, 200), (200, 100, 50)).save(path, format="HEIF", exif=exif_bytes())
    return path


async def test_heic_becomes_png_and_temp_file_is_removed(tmp_path, settings, heic_file):
    exe = fake_converter(tmp_path, WRITES_PNG)
    statuses = []

    async def status(msg):
        statuses.append(msg)

    async with heic.model_image(heic_file, "image/heic", settings.with_overrides(heic2png=str(exe)), status) as (path, mime):
        assert mime == "image/png"
        assert path != heic_file and path.read_bytes().startswith(b"\x89PNG")
        converted = path

    assert not converted.exists()
    assert statuses == ["Converting HEIC to PNG…"]


async def test_other_images_pass_through(tmp_path, settings):
    exe = fake_converter(tmp_path, "raise SystemExit('must not run')")
    jpg = tmp_path / "a.jpg"
    jpg.write_bytes(b"jpeg")

    async with heic.model_image(jpg, "image/jpeg", settings.with_overrides(heic2png=str(exe))) as got:
        assert got == (jpg, "image/jpeg")


async def test_failure_or_missing_tool_sends_heic(tmp_path, settings, heic_file, monkeypatch):
    failing = fake_converter(tmp_path, FAILS)
    async with heic.model_image(heic_file, "image/heic", settings.with_overrides(heic2png=str(failing))) as got:
        assert got == (heic_file, "image/heic")

    async with heic.model_image(heic_file, "image/heic", settings.with_overrides(heic2png="off")) as got:
        assert got == (heic_file, "image/heic")

    monkeypatch.setattr(heic.shutil, "which", lambda name: None)
    monkeypatch.setattr(heic, "REPO_BINARY", tmp_path / "not-built")
    async with heic.model_image(heic_file, "image/heic", settings) as got:
        assert got == (heic_file, "image/heic")


async def test_vision_model_gets_the_png(tmp_path, monkeypatch, settings, heic_file):
    exe = fake_converter(tmp_path, WRITES_PNG)
    fake = FakeCompletions([json.dumps(GOOD)])
    monkeypatch.setattr(vision, "_client", lambda s: SimpleNamespace(chat=SimpleNamespace(completions=fake)))
    item = Item(id="i1", kind="image", label="IMG_0001.HEIC", path=heic_file, mime_type="image/heic",
                original="IMG_0001.HEIC", media="media/IMG_0001.HEIC")
    ctx = SubjectContext(slug="mai", name="Mai", relationship="friend", aliases=[], known="")
    vs = settings.with_overrides(vision_api_key="k", heic2png=str(exe))

    result = await analyze_image(ExplodingGemini(), vs, ctx, item, _noop)

    parts = fake.calls[0]["messages"][1]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "taken: 2024-03-12 14:05" in parts[1]["text"] and "Quận Một" in parts[1]["text"]
    assert "## Photo details" in result.markdown and "google.com/maps" in result.markdown
    assert result.extra_meta["place"] == "Quận Một, Ho Chi Minh City, Vietnam"
    assert result.extra_meta["taken"] == "2024-03-12T14:05+07:00"


@pytest.mark.skipif(heic.converter(SimpleNamespace(heic2png="")) is None, reason="heic2png is not built")
async def test_real_heic2png(tmp_path, settings, heic_file):
    async with heic.model_image(heic_file, "image/heic", settings) as (path, mime):
        assert mime == "image/png"
        png = Image.open(io.BytesIO(path.read_bytes()))
        assert png.format == "PNG" and png.size == (300, 200)
        assert not png.getexif().get_ifd(ExifTags.IFD.GPSInfo)  # no metadata: the position stays here

    big = tmp_path / "big.heic"
    Image.new("RGB", (4032, 3024), (10, 20, 30)).save(big, format="HEIF")
    out = tmp_path / "big.png"
    await heic.convert(big, out, heic.converter(settings), max_size=2048)
    assert Image.open(out).size == (2048, 1536)
