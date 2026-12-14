"""Personal data stays out of caches, logs and other servers (TSK-009.8; shogai/privacy.py)."""

import logging
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from shogai import heic, privacy
from shogai.keychain import AppKeys, Keychain
from shogai.main import create_app
from test_keychain import KEY, FakeSecurity

NAME = "Quillon Brevaszky"
NOTE = f"could not parse the note: '{NAME} phone +84 977 316 452'"  # tracebacks show source lines: not this one


def _app_with_ui(settings, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    (dist / "assets" / "main.js").write_text("console.log(1)")
    return create_app(settings=settings.with_overrides(frontend_dist=dist))


def test_api_answers_are_never_cached_on_disk(settings, tmp_path):
    with TestClient(_app_with_ui(settings, tmp_path)) as client:
        slug = client.post("/api/people", json={"name": NAME}).json()["slug"]
        photo = settings.data_dir / "people" / slug / "media" / "photo.jpg"
        photo.parent.mkdir(parents=True, exist_ok=True)
        photo.write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg")

        for path in ("/api/health", "/api/people", f"/api/people/{slug}", f"/api/people/{slug}/media/photo.jpg"):
            reply = client.get(path)
            assert reply.status_code == 200, path
            assert reply.headers.get_list("cache-control") == ["no-store"], path
        # The UI's files may be cached: they hold no personal data.
        assert "cache-control" not in client.get("/assets/main.js").headers


def test_the_ui_page_loads_nothing_from_elsewhere(settings, tmp_path):
    with TestClient(_app_with_ui(settings, tmp_path)) as client:
        for path in ("/", "/people/quillon-brevaszky", "/index.html"):
            policy = client.get(path).headers["content-security-policy"]
            directives = dict(d.split(" ", 1) for d in policy.split("; "))
            assert directives["default-src"] == "'self'"
            assert directives["img-src"] == "'self' data: blob:"  # no https: a remote image in a note stays unloaded
            assert directives["connect-src"] == "'self'"
            assert "http" not in policy and "*" not in policy


def _failure() -> Exception:
    try:
        try:
            {}[NAME]
        except KeyError as exc:
            raise ValueError(NOTE) from exc
    except ValueError as exc:
        return exc


def test_tracebacks_keep_the_place_and_hide_the_message():
    text = privacy.hidden_traceback(_failure())
    assert NAME not in text and "977" not in text
    assert "KeyError: (message hidden, 19 characters)" in text
    assert "ValueError: (message hidden, 67 characters)" in text
    assert "direct cause" in text and "_failure" in text and "test_privacy.py" in text


def test_the_apps_log_formatters_hide_messages():
    exc = _failure()
    record = logging.LogRecord("shogai", logging.ERROR, __file__, 1, "Import failed.", None,
                               (type(exc), exc, exc.__traceback__))
    for formatter in (privacy.PrivateFormatter("%(message)s"), privacy.PrivateUvicornFormatter("%(levelprefix)s %(message)s")):
        record.exc_text = None
        text = formatter.format(record)
        assert text.splitlines()[0].endswith("Import failed.") and NAME not in text and "ValueError" in text


def test_the_apps_log_config_routes_every_logger_through_them():
    config = privacy.app_log_config()
    assert config["formatters"]["default"]["()"] == "shogai.privacy.PrivateUvicornFormatter"
    assert config["root"]["handlers"] == ["plain"]
    assert config["formatters"]["plain"]["()"] == "shogai.privacy.PrivateFormatter"


async def test_a_failed_heic_conversion_logs_no_path_or_name(settings, tmp_path, caplog):
    media = tmp_path / "people" / "quillon-brevaszky" / "media"
    media.mkdir(parents=True)
    photo = media / f"{NAME} birthday.heic"
    photo.write_bytes(b"not a heic")
    exe = tmp_path / "heic2png"
    exe.write_text('#!/bin/sh\necho "heic2png: cannot read $1: Invalid input" >&2\nexit 1\n')
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)

    with caplog.at_level(logging.WARNING, logger="shogai"):
        async with heic.model_image(photo, "image/heic", settings.with_overrides(heic2png=str(exe))) as (sent, _):
            assert sent == photo  # the original goes instead
    assert "could not convert a photo (heic2png: cannot read <photo>: Invalid input)" in caplog.text
    assert "Brevaszky" not in caplog.text and str(tmp_path) not in caplog.text


def test_a_saved_key_never_reaches_the_log(settings, caplog):
    app_settings = settings.with_overrides(gemini_api_key=None, app_keys=AppKeys(Keychain(run=FakeSecurity())))
    with caplog.at_level(logging.DEBUG), TestClient(create_app(settings=app_settings)) as client:
        assert client.put("/api/models/gemini-key", json={"key": KEY}).status_code == 200
        assert client.delete("/api/models/gemini-key").status_code == 200
    assert "Gemini API key saved in the keychain." in caplog.text
    assert KEY not in caplog.text and KEY[-8:] not in caplog.text

