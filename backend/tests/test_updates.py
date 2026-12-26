"""Updates of the macOS app: which releases it trusts and offers, the download, the checks on the new app, and the
routes. GitHub is an httpx.MockTransport and the keys are made here: nothing leaves this machine. The parts that need
macOS's own tools (a real DMG, codesign) run on a Mac only; the swap itself is the shell's (desktop/src/update.rs)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
from tenacity import wait_none

from shogai import updates as module
from shogai.config import DEFAULT_UPDATE_URL, load_settings
from shogai.main import create_app
from shogai.updates import (APP_NAME, KEYS_FILE, SIGNED_AS, Release, UpdateError, Updates, is_newer, read_feed,
                            read_keys, sign_feed)

FEED = "https://updates.test/update.json"
DMG_URL = "https://updates.test/v0.4.0/Shogai-0.4.0-arm64.dmg"
KEY = Ed25519PrivateKey.generate()
NOW = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
on_mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs hdiutil, ditto and codesign")


def release(dmg: bytes = b"a disk image", **changes) -> Release:
    return Release(**{
        "app": "app.shogai.Shogai", "version": "0.4.0", "commit": "abc1234", "published": "2026-12-24T08:00:00Z",
        "arch": "arm64", "min_macos": "14.0", "file": "Shogai-0.4.0-arm64.dmg", "url": DMG_URL, "size": len(dmg),
        "unpacked_size": 1000, "sha256": hashlib.sha256(dmg).hexdigest(), "notes": "- Faster search",
        "page": "https://updates.test/releases/v0.4.0", **changes})


class GitHub:
    """Serves update.json and the DMG. `drop_after` ends the connection after that many bytes of the DMG, once."""

    def __init__(self):
        self.dmg = b"a disk image" * 20_000
        self.feed = ""
        self.requests: list[httpx.Request] = []
        self.offline = False
        self.ranges = True
        self.drop_after: int | None = None
        self.publish()

    def publish(self, key: Ed25519PrivateKey = KEY, **changes) -> Release:
        announced = release(self.dmg, **changes)
        self.feed = sign_feed(announced, key)
        return announced

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.offline:
            raise httpx.ConnectError("no network", request=request)
        self.requests.append(request)
        if str(request.url) == FEED:
            return httpx.Response(200, text=self.feed)
        if str(request.url) != DMG_URL:
            return httpx.Response(404)
        start = 0
        if self.ranges and "range" in request.headers:
            start = int(request.headers["range"].removeprefix("bytes=").removesuffix("-"))
        return httpx.Response(206 if start else 200, stream=self._body(start))

    def _body(self, start: int) -> httpx.SyncByteStream:
        github = self

        class Body(httpx.SyncByteStream):
            def __iter__(self):
                stop, github.drop_after = github.drop_after, None
                for at in range(start, len(github.dmg), 10_000):
                    if stop is not None and at - start >= stop:
                        raise httpx.ReadError("connection lost")
                    yield github.dmg[at:at + 10_000]

        return Body()

    @property
    def asked(self) -> list[str]:
        return [str(r.url) for r in self.requests]


@pytest.fixture
def github():
    return GitHub()


@pytest.fixture
def app_settings(settings, tmp_path):
    return settings.with_overrides(desktop=True, update_url=FEED, updates_dir=tmp_path / "updates")


@pytest.fixture
def installed(tmp_path):
    """The app that runs, in a folder the user may change."""
    app = tmp_path / "Applications" / APP_NAME
    app.mkdir(parents=True)
    return app


@pytest.fixture
def make(app_settings, github, installed, monkeypatch):
    monkeypatch.setattr(module, "VERSION", "0.3.3")

    def updates(settings=None, **options) -> Updates:
        options = {"keys": [KEY.public_key()], "app": installed, "clock": lambda: NOW, "macos": "15.3",
                   "retry_wait": wait_none(), "transport": httpx.MockTransport(github.handler), **options}
        return Updates(settings or app_settings, **options)

    return updates


@pytest.fixture
def no_mac_tools(monkeypatch):
    """Take a DMG for good and put an empty app in ready/: the checks on a real one are tested on a Mac below."""

    def prepare(self, announced, dmg):
        (self.dir / "ready" / APP_NAME).mkdir(parents=True)
        self._state["ready"] = announced.version
        self._save()

    monkeypatch.setattr(Updates, "_prepare", prepare)


def finish(updates: Updates) -> str:
    updates._worker.join(20)
    assert not updates.busy()
    return updates.phase()


# ------------------------------------------------------- versions, keys, trust
def test_versions_sort_as_versions():
    order = ["0.3.3", "0.3.10", "0.4.0-beta.2", "0.4.0-beta.10", "0.4.0-rc.1", "0.4.0", "1.0.0"]
    for older, newer in zip(order, order[1:]):
        assert is_newer(newer, older) and not is_newer(older, newer)
    assert not is_newer("0.4.0", "0.4.0")
    assert not is_newer("0.4.0", "unknown") and not is_newer("latest", "0.3.3")  # not versions: nothing is offered


def test_only_a_file_signed_with_a_known_key_counts():
    old_key, stranger = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    announced = release()
    assert read_feed(sign_feed(announced, KEY), [old_key.public_key(), KEY.public_key()]) == announced
    with pytest.raises(UpdateError, match="not signed"):
        read_feed(sign_feed(announced, stranger), [KEY.public_key()])
    with pytest.raises(UpdateError, match="not signed"):
        read_feed(sign_feed(announced, KEY), [])


def test_a_changed_or_borrowed_signature_does_not_count():
    envelope = json.loads(sign_feed(release(), KEY))
    changed = {**envelope, "signed": envelope["signed"].replace(DMG_URL, "https://evil.test/Shogai.dmg")}
    assert changed != envelope
    with pytest.raises(UpdateError, match="not signed"):
        read_feed(json.dumps(changed), [KEY.public_key()])
    # The same text signed for another purpose, without this format's own prefix.
    plain = base64.b64encode(KEY.sign(envelope["signed"].encode())).decode()
    with pytest.raises(UpdateError, match="not signed"):
        read_feed(json.dumps({**envelope, "signature": plain}), [KEY.public_key()])


@pytest.mark.parametrize("text", ["", "not json", "[]", "{}", '{"signed": 1, "signature": "AA=="}',
                                  '{"signed": "{}", "signature": "not base64!"}', "<html>Not found</html>"])
def test_an_unreadable_file_is_an_error_not_a_crash(text):
    with pytest.raises(UpdateError, match="can't be read"):
        read_feed(text, [KEY.public_key()])


@pytest.mark.parametrize("change", [
    {"app": "com.example.Other"}, {"arch": "x86_64"}, {"version": "latest"}, {"file": "../../Shogai.dmg"},
    {"file": "Shogai.zip"}, {"url": "http://updates.test/Shogai.dmg"}, {"url": "file:///tmp/Shogai.dmg"},
    {"sha256": "abc"}, {"size": 0}, {"size": "12"}, {"page": "javascript:alert(1)"},
])
def test_even_a_signed_file_must_make_sense(change):
    signed = json.dumps({**release().model_dump(), **change})
    signature = base64.b64encode(KEY.sign(SIGNED_AS + signed.encode())).decode()
    with pytest.raises(UpdateError, match="can't read the update information"):
        read_feed(json.dumps({"signed": signed, "signature": signature}), [KEY.public_key()])


def test_fields_a_later_version_adds_are_ignored():
    signed = json.dumps({**release().model_dump(), "min_version": "0.4.0"})
    signature = base64.b64encode(KEY.sign(SIGNED_AS + signed.encode())).decode()
    assert read_feed(json.dumps({"signed": signed, "signature": signature}), [KEY.public_key()]) == release()


def test_the_keys_file(tmp_path):
    public = base64.urlsafe_b64encode(KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    file = tmp_path / "keys.txt"
    file.write_text(f"# a comment\n\n{public}\n{public.rstrip('=')}\n")
    assert [key.public_bytes_raw() for key in read_keys(file)] == [KEY.public_key().public_bytes_raw()] * 2
    assert read_keys(tmp_path / "none.txt") == []
    read_keys(KEYS_FILE)  # the one that ships can be read


# ----------------------------------------------------------- where it is off
def test_only_the_mac_app_updates_itself(make, app_settings, github):
    for off in ({"desktop": False}, {"offline": True}, {"update_url": None}):
        assert not make(app_settings.with_overrides(**off)).enabled
    assert not make(keys=[]).enabled  # a build nobody made a key for
    updates = make(app_settings.with_overrides(offline=True))
    updates.start()
    updates.stop()
    assert github.requests == [] and not updates.dir.exists()


def test_the_address_setting(monkeypatch):
    monkeypatch.delenv("SHOGAI_UPDATE_URL")
    assert load_settings().update_url == DEFAULT_UPDATE_URL
    assert DEFAULT_UPDATE_URL.startswith("https://github.com/") and "/releases/latest/" in DEFAULT_UPDATE_URL
    monkeypatch.setenv("SHOGAI_UPDATE_URL", "off")
    assert load_settings().update_url is None


# ------------------------------------------------------------------ the check
def test_a_newer_release_is_offered_and_remembered(make, github):
    updates = make()
    assert updates.phase() == "none"
    updates.check()
    seen = updates.snapshot()
    assert seen["phase"] == "available" and seen["by_hand"] is None
    assert seen["offer"] == {"version": "0.4.0", "published": "2026-12-24T08:00:00Z", "notes": "- Faster search",
                             "page": "https://updates.test/releases/v0.4.0", "size": len(github.dmg), "problem": None}
    assert datetime.fromisoformat(seen["checked_at"]) == NOW
    assert make().snapshot()["offer"] == seen["offer"]  # after a restart, without asking again
    assert github.asked == [FEED]


def test_the_check_says_nothing_about_the_user(make, github):
    make().check()
    request = github.requests[0]
    assert request.content == b"" and request.url.query == b""
    assert request.headers["user-agent"] == "Shogai/0.3.3"
    assert not {"cookie", "authorization", "x-install-id", "referer"} & set(request.headers)


@pytest.mark.parametrize("version", ["0.3.3", "0.3.2", "0.3.3-beta.1"])
def test_the_same_or_an_older_release_is_not_offered(make, github, version):
    github.publish(version=version)
    updates = make()
    updates.check()
    assert updates.offer is None and updates.phase() == "none"
    with pytest.raises(UpdateError, match="no longer the newest"):
        updates.start_download(version)


def test_a_release_for_a_newer_macos_is_shown_but_not_installed(make, github):
    github.publish(min_macos="16.0")
    updates = make()
    updates.check()
    assert "needs macOS 16.0 or later, and this Mac has 15.3" in updates.snapshot()["offer"]["problem"]
    with pytest.raises(UpdateError, match="Update macOS first"):
        updates.start_download("0.4.0")


def test_a_failed_check_keeps_what_was_known(make, github):
    updates = make()
    updates.check()
    github.offline = True
    with pytest.raises(UpdateError, match="internet connection"):
        updates.check()
    assert updates.offer.version == "0.4.0"
    github.offline = False
    github.publish(key=Ed25519PrivateKey.generate(), version="0.5.0")
    with pytest.raises(UpdateError, match="not signed"):
        updates.check()
    assert updates.offer.version == "0.4.0"


def test_an_endless_answer_is_cut_off(make, github):
    github.feed = "x" * (module.MAX_FEED_BYTES + 1)
    with pytest.raises(UpdateError, match="can't be read"):
        make().check()


def test_the_daily_check(make, github):
    now = [NOW]
    updates = make(clock=lambda: now[0])
    updates.check_if_due()
    assert len(github.requests) == 1
    now[0] += timedelta(hours=23)
    updates.check_if_due()
    assert len(github.requests) == 1  # not a day yet
    now[0] += timedelta(hours=1)
    github.offline = True
    updates.check_if_due()  # fails quietly…
    github.offline = False
    updates.check_if_due()  # …and is tried again at the next look
    assert len(github.requests) == 2
    now[0] += timedelta(days=3)
    updates.set_auto(False)
    updates.check_if_due()
    assert len(github.requests) == 2
    again = make(clock=lambda: now[0])
    assert again.auto is False  # saved
    now[0] -= timedelta(days=30)  # the clock was set back: a check that lies in the future is no reason to wait
    again.set_auto(True)
    again.check_if_due()
    assert len(github.requests) == 3


def test_the_daily_check_runs_by_itself(make, github, monkeypatch):
    monkeypatch.setattr(module, "FIRST_LOOK_S", 0.01)
    updates = make()
    updates.start()
    deadline = time.monotonic() + 10
    while updates.phase() == "none" and time.monotonic() < deadline:
        time.sleep(0.01)
    updates.stop()
    assert updates.phase() == "available" and github.asked == [FEED]  # it looks, and downloads nothing


# --------------------------------------------------------------- the download
def test_download(make, github, no_mac_tools):
    updates = make()
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    assert (updates.dir / "download" / "Shogai-0.4.0-arm64.dmg").read_bytes() == github.dmg
    assert updates.snapshot()["done_bytes"] == len(github.dmg)
    asked = len(github.requests)
    updates.start_download("0.4.0")  # again: nothing left to do
    assert not updates.busy() and len(github.requests) == asked
    assert make().phase() == "ready"  # still there after a restart of the server


def test_a_lost_connection_continues_where_it_was(make, github, no_mac_tools):
    updates = make()
    updates.check()
    github.drop_after = 100_000
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    first, second = github.requests[1:]
    assert "range" not in first.headers
    assert 0 < int(second.headers["range"].removeprefix("bytes=").removesuffix("-")) <= 100_000


def test_a_server_that_cannot_continue_starts_over(make, github, no_mac_tools):
    updates = make()
    updates.check()
    github.drop_after, github.ranges = 100_000, False
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"  # the whole file once, not its start twice


def test_no_connection_then_retry(make, github, no_mac_tools):
    updates = make()
    updates.check()
    github.offline = True
    updates.start_download("0.4.0")
    assert finish(updates) == "failed"
    assert "internet connection" in updates.snapshot()["error"]
    github.offline = False
    updates.start_download("0.4.0")
    assert finish(updates) == "ready" and updates.snapshot()["error"] is None


def test_a_file_that_is_not_the_announced_one_is_deleted(make, github, no_mac_tools):
    updates = make()
    updates.check()
    github.dmg = github.dmg[:-1] + b"!"
    updates.start_download("0.4.0")
    assert finish(updates) == "failed"
    assert "did not match" in updates.snapshot()["error"]
    assert list((updates.dir / "download").iterdir()) == []
    github.dmg = github.dmg * 2  # longer than announced
    updates.start_download("0.4.0")
    assert finish(updates) == "failed" and list((updates.dir / "download").iterdir()) == []


def test_stopping_and_continuing(make, github, no_mac_tools, monkeypatch):
    updates = make()
    updates.check()
    body = GitHub._body

    def slow(self, start):
        stream = body(self, start)

        class Slow(httpx.SyncByteStream):
            def __iter__(self):
                for chunk in stream:
                    yield chunk
                    time.sleep(0.02)

        return Slow()

    monkeypatch.setattr(GitHub, "_body", slow)
    updates.start_download("0.4.0")
    deadline = time.monotonic() + 10
    while updates.snapshot()["done_bytes"] < 20_000 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert updates.phase() == "downloading"
    updates.stop_download()
    fetched = updates.snapshot()["done_bytes"]
    assert updates.phase() == "available" and 0 < fetched < len(github.dmg)
    monkeypatch.setattr(GitHub, "_body", body)
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    assert github.requests[-1].headers["range"] == f"bytes={fetched}-"


def test_no_room_on_the_disk(make, github, monkeypatch):
    updates = make()
    updates.check()
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(10**9, 10**9, 10**6))
    updates.start_download("0.4.0")
    assert finish(updates) == "failed"
    assert "Not enough free disk space" in updates.snapshot()["error"]
    assert github.asked == [FEED]


def test_a_newer_release_replaces_the_download(make, github, no_mac_tools):
    updates = make()
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    github.publish(version="0.5.0", file="Shogai-0.5.0-arm64.dmg")
    updates.check()
    assert updates.phase() == "available" and updates.offer.version == "0.5.0"
    assert (updates.dir / "ready" / APP_NAME).is_dir()  # 0.4.0 still goes in on quit, until 0.5.0 is there
    with pytest.raises(UpdateError, match="no longer the newest"):
        updates.restart("0.4.0")
    updates.start_download("0.5.0")
    updates._worker.join(20)
    assert [p.name for p in (updates.dir / "download").iterdir()] == ["Shogai-0.5.0-arm64.dmg"]


def test_a_withdrawn_release_is_not_installed(make, github, no_mac_tools):
    updates = make()
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    github.publish(version="0.3.3")  # the developer took 0.4.0 back: 0.3.3 is the latest again
    updates.check()
    assert updates.phase() == "none" and not (updates.dir / "ready").exists()


# ---------------------------------------------------------------- the install
def test_restart_asks_the_shell(make, no_mac_tools):
    updates = make()
    updates.check()
    with pytest.raises(UpdateError, match="not ready"):
        updates.restart("0.4.0")
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    updates.restart("0.4.0")
    assert (updates.dir / "restart").read_text() == "0.4.0\n"


def test_after_the_update(make, github, no_mac_tools, monkeypatch):
    updates = make()
    updates.start()
    assert updates.snapshot()["updated_from"] is None  # a first launch is no update
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    updates.stop()

    monkeypatch.setattr(module, "VERSION", "0.4.0")  # the shell put it in place and opened it
    new = make()
    new.start()
    new.stop()
    seen = new.snapshot()
    assert (seen["updated_from"], seen["version"], seen["notes"]) == ("0.3.3", "0.4.0", "- Faster search")
    assert seen["phase"] == "none" and seen["offer"] is None
    assert sorted(p.name for p in new.dir.rglob("*")) == ["download", "state.json"]  # nothing left behind
    new.seen()
    again = make()
    again.start()
    again.stop()
    assert again.snapshot()["updated_from"] is None


def test_where_the_app_cannot_replace_itself_the_user_does(make, github, installed, tmp_path, monkeypatch):
    assert make().by_hand() is None
    moved = tmp_path / "AppTranslocation" / "1234" / "d" / APP_NAME
    moved.mkdir(parents=True)
    assert "temporary copy" in make(app=moved).by_hand()
    monkeypatch.setattr(module, "running_app", lambda: None)
    assert "does not run as an app" in make(app=None).by_hand()

    calls = []
    updates = make(run=lambda command, **_: calls.append(command) or subprocess.CompletedProcess(command, 0, "", ""))
    installed.parent.chmod(0o555)
    try:
        if not os.access(installed.parent, os.W_OK):  # root may write anywhere
            assert "may not change the folder" in updates.by_hand()
            updates.check()
            updates.start_download("0.4.0")
            assert finish(updates) == "ready" and not (updates.dir / "ready").exists()
            with pytest.raises(UpdateError):
                updates.restart("0.4.0")
            updates.open_installer("0.4.0")
            assert calls == [["/usr/bin/open", str(updates.dir / "download" / "Shogai-0.4.0-arm64.dmg")]]
    finally:
        installed.parent.chmod(0o755)


def test_what_the_shell_reports(make, github, no_mac_tools):
    updates = make()
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    # macOS refused the swap: the user installs this version by hand, from the DMG that is still there.
    (updates.dir / "failed").write_text("install 0.4.0\nOperation not permitted\n")
    assert "did not let" in updates.by_hand() and updates.phase() == "ready"
    # The next version is tried again.
    github.publish(version="0.5.0")
    updates.check()
    assert updates.by_hand() is None
    # A version that did not start was taken back: it is not offered again.
    (updates.dir / "failed").write_text("start 0.5.0\n")
    assert "did not start on this Mac" in updates.snapshot()["offer"]["problem"]
    with pytest.raises(UpdateError, match="did not start"):
        updates.start_download("0.5.0")


# ------------------------------------------------------- a real DMG (on a Mac)
def make_dmg(folder, version="0.4.0", break_it=False) -> bytes:
    app = folder / "dmg" / APP_NAME
    (app / "Contents/MacOS").mkdir(parents=True)
    shutil.copy("/usr/bin/true", app / "Contents/MacOS/Shogai")
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "app.shogai.Shogai", "CFBundleShortVersionString": version,
        "CFBundleExecutable": "Shogai", "CFBundlePackageType": "APPL"}))
    (app / "Contents/Resources").mkdir()
    (app / "Contents/Resources/note.txt").write_text("hello")
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True, capture_output=True)
    if break_it:
        (app / "Contents/Resources/note.txt").write_text("changed after signing")
    subprocess.run(["hdiutil", "create", "-quiet", "-fs", "HFS+", "-format", "ULFO", "-srcfolder", str(folder / "dmg"),
                    str(folder / "Shogai.dmg")], check=True, capture_output=True)
    return (folder / "Shogai.dmg").read_bytes()


@on_mac
def test_the_app_comes_out_of_the_dmg(make, github, tmp_path):
    github.dmg = make_dmg(tmp_path)
    github.publish()
    updates = make()
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "ready"
    app = updates.dir / "ready" / APP_NAME
    subprocess.run(["codesign", "--verify", "--strict", str(app)], check=True)
    assert (app / "Contents/Resources/note.txt").read_text() == "hello"
    # Nothing marks it as downloaded, so macOS opens it without Open Anyway.
    assert "com.apple.quarantine" not in subprocess.run(["xattr", "-r", str(app)], capture_output=True, text=True).stdout
    assert not (updates.dir / "staging").exists()
    assert str(updates.dir) not in subprocess.run(["mount"], capture_output=True, text=True).stdout


@on_mac
@pytest.mark.parametrize("wrong", [{"version": "0.3.9"}, {"break_it": True}])
def test_an_app_that_fails_a_check_is_not_installed(make, github, tmp_path, wrong):
    github.dmg = make_dmg(tmp_path, **wrong)
    github.publish()
    updates = make()
    updates.check()
    updates.start_download("0.4.0")
    assert finish(updates) == "failed" and updates.snapshot()["error"]
    assert not (updates.dir / "ready").exists()
    assert list((updates.dir / "download").iterdir()) == []  # the next try downloads it again
    assert str(updates.dir) not in subprocess.run(["mount"], capture_output=True, text=True).stdout


# ----------------------------------------------------------------- the routes
@pytest.fixture
def client(make, app_settings, no_mac_tools):
    app = create_app(app_settings.with_overrides(desktop=False), updates=make())
    with TestClient(app) as client:
        yield client


def test_routes_are_off_everywhere_but_in_the_mac_app(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").json()["updates"] is False
        assert client.get("/api/update").status_code == 404
        assert client.post("/api/update/check").status_code == 404
        assert client.post("/api/update/download", json={"version": "0.4.0"}).status_code == 404


def test_routes(client, github):
    updates = client.app.state.updates
    assert client.get("/api/health").json()["updates"] is True
    assert client.get("/api/update").json()["phase"] == "none"
    assert client.post("/api/update/check").json()["phase"] == "available"
    assert client.post("/api/update/restart", json={"version": "0.4.0"}).status_code == 409
    assert client.post("/api/update/download", json={"version": "0.3.9"}).status_code == 409
    assert client.post("/api/update/download", json={"version": "0.4.0"}).status_code == 200
    assert finish(updates) == "ready"
    assert client.delete("/api/update/download").json()["phase"] == "ready"

    job = client.app.state.jobs.create("ingest", "an", "An", "Consume 1 source(s)")
    busy = client.post("/api/update/restart", json={"version": "0.4.0"})
    assert busy.status_code == 409 and "still working on 1 job." in busy.json()["detail"]
    assert not (updates.dir / "restart").exists()
    job.status = "done"
    assert client.post("/api/update/restart", json={"version": "0.4.0"}).status_code == 200
    assert (updates.dir / "restart").exists()

    assert client.put("/api/update/auto", json={"auto": False}).json()["auto"] is False
    assert client.post("/api/update/seen").json()["updated_from"] is None
    github.offline = True
    down = client.post("/api/update/check")
    assert down.status_code == 502 and "internet connection" in down.json()["detail"]


def test_another_website_cannot_download_or_restart(client):
    client.post("/api/update/check")
    for path in ("download", "restart", "installer"):
        # What a page elsewhere can send without the browser asking this server first: a "simple" request.
        sent = client.post(f"/api/update/{path}", content='{"version": "0.4.0"}', headers={
            "Content-Type": "text/plain", "Origin": "https://evil.test"})
        assert sent.status_code == 422
        # With a JSON body the browser asks first, and is told no.
        asked = client.options(f"/api/update/{path}", headers={
            "Origin": "https://evil.test", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type"})
        assert asked.status_code == 400 and "access-control-allow-origin" not in asked.headers
    assert client.app.state.updates.phase() == "available"
