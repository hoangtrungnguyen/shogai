"""HEIC photos become PNG before they reach a model (the Rust heic2png tool, or a stand-in)."""

from __future__ import annotations

import io
import json
import sys
from contextlib import contextmanager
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


def test_the_apps_own_heic2png_comes_first(tmp_path, settings, monkeypatch):
    """In the macOS app, its bundled heic2png (linked to the libheif it ships) wins over one on PATH."""
    from shogai import config

    bundled = tmp_path / "app" / "bin" / "heic2png"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("#!/bin/sh\n")
    monkeypatch.setattr(heic.shutil, "which", lambda name: "/opt/homebrew/bin/" + name)

    monkeypatch.setattr(config, "BUNDLED_BIN", bundled.parent)
    assert str(heic.converter(settings)) == "/opt/homebrew/bin/heic2png"  # not executable: ignored
    bundled.chmod(0o755)
    assert heic.converter(settings) == bundled
    assert heic.converter(settings.with_overrides(heic2png="off")) is None  # "off" still wins

    monkeypatch.setattr(config, "BUNDLED_BIN", tmp_path / "source-checkout-has-none")
    assert str(heic.converter(settings)) == "/opt/homebrew/bin/heic2png"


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


# ------------------------------------------------------------------ browser previews

@contextmanager
def app_client(settings):
    from fastapi.testclient import TestClient
    from test_api import fake_analyzer, fake_synth

    from shogai.main import create_app

    app = create_app(settings=settings, analyzers={k: fake_analyzer for k in ("image", "text", "video", "audio", "academic")},
                     synthesizer=fake_synth)
    with TestClient(app) as c:
        yield c


def _stored_heic(client, settings):
    slug = client.post("/api/people", json={"name": "Mai"}).json()["slug"]
    media = settings.data_dir / "people" / slug / "media"
    media.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (300, 200), (200, 100, 50)).save(media / "20261206-120000-abcd-img-1.heic", format="HEIF", exif=exif_bytes())
    return slug, "20261206-120000-abcd-img-1.heic"


@pytest.mark.parametrize("tool", ["fake", "off"])  # heic2png, or pi-heif when it is not built
def test_media_preview_is_png_and_cached(tmp_path, settings, tool):
    s = settings.with_overrides(heic2png=str(fake_converter(tmp_path, WRITES_PNG)) if tool == "fake" else "off")
    with app_client(s) as client:
        slug, name = _stored_heic(client, s)

        original = client.get(f"/api/people/{slug}/media/{name}")
        first = client.get(f"/api/people/{slug}/media/{name}?preview=1")
        again = client.get(f"/api/people/{slug}/media/{name}?preview=1")
        listed = client.get(f"/api/people/{slug}/media").json()

    assert not original.content.startswith(b"\x89PNG")  # without ?preview the file is served as stored
    assert first.status_code == 200 and first.headers["content-type"] == "image/png"
    assert first.content.startswith(b"\x89PNG") and again.content == first.content
    assert (s.data_dir / ".cache" / "previews" / slug / f"{name}.png").is_file()
    assert [m["name"] for m in listed] == [name]  # the preview is not listed as media


def test_preview_of_broken_heic_falls_back_to_the_original(settings):
    s = settings.with_overrides(heic2png="off")
    with app_client(s) as client:
        slug, name = _stored_heic(client, s)
        (s.data_dir / "people" / slug / "media" / name).write_bytes(b"not a photo")

        r = client.get(f"/api/people/{slug}/media/{name}?preview=1")

    assert r.status_code == 200 and r.content == b"not a photo"


def test_preview_leaves_other_images_alone(settings):
    with app_client(settings) as client:
        slug = client.post("/api/people", json={"name": "Mai"}).json()["slug"]
        media = settings.data_dir / "people" / slug / "media"
        media.mkdir(parents=True)
        (media / "a.jpg").write_bytes(b"jpeg bytes")

        assert client.get(f"/api/people/{slug}/media/a.jpg?preview=1").content == b"jpeg bytes"
