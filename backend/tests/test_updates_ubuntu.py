"""Updates of the Ubuntu app: what differs from the Mac's (tests/test_updates.py), and the part that runs as root. The keys
are made here, GitHub is an httpx.MockTransport and apt is faked: nothing is installed. scripts/ubuntu-rehearsal.sh updates
a real one."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tenacity import wait_none

from shogai import install_update, updates, updates_ubuntu
from shogai.install_update import NotInstalled
from shogai.updates import UpdateError, Updates, read_feed, sign_feed
from shogai.updates_ubuntu import UbuntuRelease, UbuntuUpdates, package_version, updates_for

from test_updates import release as mac_release

FEED = "https://updates.test/update-ubuntu.json"
KEY = Ed25519PrivateKey.generate()
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
pytestmark = pytest.mark.skipif(shutil.which("dpkg-deb") is None, reason="needs dpkg-deb")


def make_deb(folder, version="0.4.0", package="shogai") -> bytes:
    root = folder / f"{package}-{version}"
    (root / "DEBIAN").mkdir(parents=True)
    (root / "DEBIAN/control").write_text(f"Package: {package}\nVersion: {package_version(version)}\nArchitecture: amd64\n"
                                         "Maintainer: A Test <test@updates.test>\nDescription: made up\n")
    (root / "opt").mkdir()
    deb = folder / f"{package}-{version}.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(deb)], check=True, capture_output=True)
    return deb.read_bytes()


def release(deb: bytes, **changes) -> UbuntuRelease:
    return UbuntuRelease(**{
        "app": "app.shogai.Shogai", "version": "0.4.0", "commit": "abc1234", "published": "2026-12-25T08:00:00Z",
        "system": "ubuntu", "arch": "amd64", "min_glibc": "2.39", "file": "shogai_0.4.0_amd64.deb",
        "url": "https://updates.test/shogai_0.4.0_amd64.deb", "size": len(deb), "unpacked_size": 1000,
        "sha256": hashlib.sha256(deb).hexdigest(), "notes": "- Faster search", "page": "https://updates.test/v0.4.0", **changes})


@pytest.fixture
def github(tmp_path):
    state = SimpleNamespace(deb=make_deb(tmp_path), feed=None)
    state.feed = sign_feed(release(state.deb), KEY)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == FEED:
            return httpx.Response(200, text=state.feed) if state.feed else httpx.Response(404)
        return httpx.Response(200, content=state.deb)

    state.transport = httpx.MockTransport(handler)
    return state


@pytest.fixture
def make(settings, tmp_path, github, monkeypatch):
    monkeypatch.setattr(updates, "VERSION", "0.3.4")
    pkexec = tmp_path / "pkexec"
    pkexec.touch()
    monkeypatch.setattr(updates_ubuntu, "PKEXEC", pkexec)

    def updater(**options) -> UbuntuUpdates:
        options = {"keys": [KEY.public_key()], "app": tmp_path, "glibc": "2.43", "clock": lambda: NOW,
                   "retry_wait": wait_none(), "transport": github.transport, **options}
        return UbuntuUpdates(settings.with_overrides(desktop=True, update_url=FEED, updates_dir=tmp_path / "updates"), **options)

    return updater


def download(u: Updates) -> str:
    u.check()
    u.start_download("0.4.0")
    u._worker.join(20)
    return u.phase()


# ------------------------------------------------------------------ the file
def test_neither_app_takes_the_others_file(github):
    for announced, kind in ((mac_release(), UbuntuRelease), (release(github.deb), updates.Release)):
        with pytest.raises(UpdateError, match="can't read the update information"):
            read_feed(sign_feed(announced, KEY), [KEY.public_key()], kind)
    assert read_feed(github.feed, [KEY.public_key()], UbuntuRelease) == release(github.deb)


@pytest.mark.parametrize("change", [{"file": "../shogai_0.4.0_amd64.deb"}, {"file": "shogai_0.4.0_amd64.deb; reboot"},
                                    {"file": "-oAPT::X=1_amd64.deb"}, {"arch": "arm64"}, {"system": "macos"}])
def test_even_a_signed_file_must_make_sense(github, change):
    signed = json.dumps({**release(github.deb).model_dump(), **change})
    with pytest.raises(ValueError):
        UbuntuRelease.model_validate_json(signed)


def test_a_beta_comes_before_its_release_for_dpkg_too():
    for older, newer in (("1.0.0-beta.1", "1.0.0"), ("0.3.4", "1.0.0-beta.1"), ("0.9.0", "0.10.0")):
        assert subprocess.run(["dpkg", "--compare-versions", package_version(older), "lt", package_version(newer)]).returncode == 0


def test_linux_has_its_own_updates_and_address(settings, monkeypatch):
    monkeypatch.setattr(updates_ubuntu.sys, "platform", "linux")
    assert isinstance(updates_for(settings), UbuntuUpdates)
    monkeypatch.setattr(updates_ubuntu.sys, "platform", "darwin")
    assert type(updates_for(settings)) is Updates


# ------------------------------------------------------- from offer to install
def test_the_package_waits_for_the_shell(make, github):
    u = make()
    assert download(u) == "ready" and u.by_hand() is None and u.snapshot()["command"] is None
    ready = u.dir / "ready"
    assert (ready / "shogai.deb").read_bytes() == github.deb
    assert (ready / "update.json").read_text() == github.feed and (ready / "version").read_text() == "0.4.0\n"
    u.restart("0.4.0")
    assert (u.dir / "restart").read_text() == "0.4.0\n"


def test_after_the_update_nothing_is_left(make, monkeypatch):
    u = make()
    u.start()
    assert download(u) == "ready"
    u.stop()
    monkeypatch.setattr(updates, "VERSION", "0.4.0")
    new = make()
    new.start()
    new.stop()
    assert new.snapshot()["updated_from"] == "0.3.4" and new.phase() == "none"
    assert sorted(p.name for p in new.dir.rglob("*")) == ["download", "state.json"]


def test_a_package_that_is_something_else_is_refused(make, github, tmp_path):
    for deb in (make_deb(tmp_path, version="0.3.9"), make_deb(tmp_path, package="other"), b"not a package"):
        github.deb = deb
        github.feed = sign_feed(release(deb), KEY)
        u = make()
        assert download(u) == "failed" and "does not hold the version" in u.snapshot()["error"]
        assert not (u.dir / "ready").exists() and not list((u.dir / "download").iterdir())


def test_an_older_ubuntu_is_told_so(make):
    u = make(glibc="2.35")
    u.check()
    assert "Update Ubuntu first" in u.snapshot()["offer"]["problem"]
    with pytest.raises(UpdateError, match="newer version of Ubuntu"):
        u.start_download("0.4.0")


def test_a_release_without_an_ubuntu_package_is_looked_at_once_a_day(make, github):
    github.feed = None
    u = make()
    with pytest.raises(UpdateError, match="no Ubuntu package yet"):
        u.check()
    assert u.snapshot()["checked_at"] == NOW.isoformat(timespec="seconds") and u.phase() == "none"


def test_by_hand_the_user_gets_the_command(make, monkeypatch):
    monkeypatch.setattr(updates_ubuntu, "installed_app", lambda: None)
    u = make(app=None)
    u.check()
    assert "not installed from its Ubuntu package" in u.by_hand() and u.command() is None  # nothing downloaded yet
    assert download(u) == "ready" and not (u.dir / "ready").exists()
    assert u.command() == f"sudo apt install {u.dir}/download/shogai_0.4.0_amd64.deb"
    with pytest.raises(UpdateError, match="not ready"):
        u.restart("0.4.0")


def test_an_install_that_failed_says_why_and_how_to_go_on(make):
    u = make()
    assert download(u) == "ready"
    (u.dir / "failed").write_text("install 0.4.0\napt said: a broken package\n")
    assert "a broken package" in u.by_hand() and u.phase() == "ready"
    # With sudo, but through the program that checks the signature: this folder is anyone's who runs as the user.
    assert u.command() == f"sudo /opt/shogai/install-update {u.dir}/download/shogai_0.4.0_amd64.deb {u.dir}/update.json"
    assert (u.dir / "update.json").read_text() == (u.dir / "ready/update.json").read_text()


def test_files_that_were_not_the_published_ones_are_fetched_again(make):
    u = make()
    assert download(u) == "ready"
    (u.dir / "ready/shogai.deb").write_bytes(b"swapped")
    (u.dir / "failed").write_text("download 0.4.0\nThe downloaded package is not the published one.\n")
    again = make()  # the shell starts the server again
    again.start()
    again.stop()
    assert again.phase() == "available" and again.by_hand() is None and again.command() is None
    assert not (again.dir / "ready").exists() and not (again.dir / "failed").exists()
    assert download(again) == "ready"


# ---------------------------------------------------------------- as root
@pytest.fixture
def root(tmp_path, github, monkeypatch):
    """install_update as pkexec would start it, with an apt that writes down what it was given."""
    apt = SimpleNamespace(calls=[], stderr="", code=0, installed="0.4.0")

    def run(command, **options):
        if command[0] == "/usr/bin/apt-get":
            package = command[-1]
            apt.calls.append((command[1:-1], open(package, "rb").read(), os.stat(os.path.dirname(package)).st_mode & 0o777))
            assert options["env"]["PATH"] == "/usr/sbin:/usr/bin:/sbin:/bin" and "LD_PRELOAD" not in options["env"]
            return subprocess.CompletedProcess(command, apt.code, "", apt.stderr)
        return subprocess.CompletedProcess(command, 0, apt.installed, "")

    monkeypatch.setattr(install_update, "subprocess", SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(install_update.os, "geteuid", lambda: 0)
    monkeypatch.setattr(install_update, "read_keys", lambda: [KEY.public_key()])
    monkeypatch.setattr(install_update, "VERSION", "0.3.4")
    monkeypatch.setattr(install_update, "WORK", tmp_path)
    apt.deb, apt.feed = tmp_path / "ready.deb", tmp_path / "update.json"
    apt.deb.write_bytes(github.deb)
    apt.feed.write_text(github.feed)
    apt.go = lambda: install_update.main([str(apt.deb), str(apt.feed)])
    apt.left = lambda: list(tmp_path.glob("shogai-update-*"))
    return apt


def test_a_genuine_newer_version_is_installed(root, github, capsys):
    assert root.go() == 0 and capsys.readouterr().out == "0.4.0\n"
    ((options, given, mode),) = root.calls
    assert given == github.deb and mode == 0o755 and "--no-remove" in options
    assert root.left() == []


def test_nothing_else_is(root, github, tmp_path, monkeypatch, capsys):
    genuine_feed, genuine_deb = root.feed.read_text(), root.deb.read_bytes()

    def refused(because: str):
        assert root.go() == install_update.NOT_PUBLISHED
        assert because in capsys.readouterr().err and root.calls == [] and root.left() == []
        for file, data in ((root.feed, genuine_feed.encode()), (root.deb, genuine_deb)):
            file.unlink(missing_ok=True)
            file.write_bytes(data)

    root.feed.write_text(sign_feed(release(github.deb), Ed25519PrivateKey.generate()))
    refused("not signed")
    root.feed.write_text(sign_feed(mac_release(version="9.9.9"), KEY))
    refused("can't read the update information")
    for old in ("0.3.4", "0.3.3"):  # genuine once, but a step back
        root.feed.write_text(sign_feed(release(github.deb, version=old), KEY))
        refused("is not newer")
    evil = make_deb(tmp_path, version="6.6.6")
    root.deb.write_bytes(evil)  # swapped after the backend's check
    refused("not the published one")
    root.deb.write_bytes(genuine_deb + b"more")
    refused("not the published one")
    root.deb.unlink()
    root.deb.symlink_to("/etc/shadow")
    refused("not there any more")
    root.deb.unlink()
    os.mkfifo(root.deb)
    refused("is not a file")
    root.feed.unlink()
    refused("not there any more")
    root.feed.write_text("x" * 10_000_000)
    refused("can't be read")
    monkeypatch.setattr(install_update.shutil, "disk_usage", lambda _: SimpleNamespace(free=1_000_000))
    assert root.go() == install_update.TRY_LATER and "Not enough free disk space" in capsys.readouterr().err
    assert root.calls == []


@pytest.mark.parametrize("stderr, status, says", [
    ("E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 1 (apt)", 75, "Another program"),
    ("E: Failed to fetch http://x  Could not resolve\nE: Unable to fetch some archives", 75, "internet connection"),
    ("W: something\nE: Sub-process /usr/bin/dpkg returned an error code (1)", 1, "apt said: Sub-process"),
    ("", 1, "exit status 100"),
])
def test_what_apt_says_is_passed_on(root, capsys, stderr, status, says):
    root.stderr, root.code = stderr, 100
    assert root.go() == status and says in capsys.readouterr().err
    assert root.left() == []


def test_a_success_that_changed_nothing_is_none(root, capsys):
    root.installed = "0.3.4"
    assert root.go() == 1 and "the installed version is 0.3.4" in capsys.readouterr().err


def test_only_root_may_run_it(root, monkeypatch, capsys):
    monkeypatch.setattr(install_update.os, "geteuid", lambda: 1000)
    assert root.go() == 1 and "pkexec" in capsys.readouterr().err and root.calls == []


def test_an_error_names_the_reason_not_a_traceback(root, monkeypatch, capsys):
    monkeypatch.setattr(install_update, "apt_install", lambda _: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
    assert root.go() == 1 and capsys.readouterr().err == "The update could not be installed (Permission denied).\n"
    assert isinstance(NotInstalled("x"), Exception)
