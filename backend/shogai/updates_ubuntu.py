"""Updates of the Ubuntu app, which is installed from a .deb package (scripts/ubuntu-app.sh).

Finding, checking and downloading a new version is shogai/updates.py, as in the Mac app. What differs:

- Where it looks: `update-ubuntu.json`, beside the package on the latest GitHub release (scripts/publish-ubuntu.sh),
  signed with the same key. It cannot be taken for the Mac app's update.json, nor the other way round. A release whose
  Ubuntu package is not published yet has no such file.
- The install: the app is in /opt, which belongs to root. When the user presses Restart to update, the shell
  (desktop/src/update_ubuntu.rs) stops the server and has Ubuntu ask for an administrator's password; then
  shogai/install_update.py, as root, checks the signature again and gives the package to apt. Nothing is installed when
  the user quits: a password window nobody asked for would look like an attack.
- By hand, after an install that failed or where no password can be asked for: the same program, with sudo. Only where
  the app was not installed from its package is it `sudo apt install`, which checks nothing.

ready/ holds what the shell passes on: shogai.deb, the signed update.json, and the version, for the shell to read.
update.json beside it is for the command by hand. `failed` is the shell's word on how an install went: "install <version>"
(that version is installed by hand), or "download <version>" (its files were not the published ones: they are deleted).
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import Field

from .config import PROJECT_DIR, Settings
from .store import atomic_write
from .updates import Announced, UpdateError, Updates, _numbers

PREFIX = Path("/opt/shogai")
PACKAGE_LIST = Path("/var/lib/dpkg/info/shogai.list")  # dpkg's list of the package's files, while it is installed
PKEXEC = Path("/usr/bin/pkexec")


class UbuntuRelease(Announced):
    """update-ubuntu.json: the Ubuntu app's."""

    system: Literal["ubuntu"]
    arch: Literal["amd64"]
    min_glibc: str = Field(pattern=r"^\d{1,3}\.\d{1,3}$")
    file: str = Field(pattern=r"^shogai_[0-9A-Za-z][0-9A-Za-z.-]*_amd64\.deb$", max_length=120)


def package_version(version: str) -> str:
    """`version` as the package spells it: dpkg sorts 1.0.0~beta.1 before 1.0.0, but 1.0.0-beta.1 after it."""
    return version.replace("-", "~", 1)


def installed_app() -> Path | None:
    """/opt/shogai, when this server runs from there and dpkg put it there."""
    return PREFIX if PROJECT_DIR.parent == PREFIX and PACKAGE_LIST.is_file() else None


def _glibc() -> str:
    try:
        return (os.confstr("CS_GNU_LIBC_VERSION") or "").rpartition(" ")[2]
    except (AttributeError, OSError, ValueError):
        return ""


class UbuntuUpdates(Updates):
    kind = UbuntuRelease
    ready_name = "shogai.deb"

    def __init__(self, settings: Settings, *, app: Path | None = None, glibc: str | None = None, **options: Any):
        super().__init__(settings, app=app or installed_app(), **options)
        self._glibc = _glibc() if glibc is None else glibc

    def _problem(self, release: UbuntuRelease) -> str | None:
        if _numbers(self._glibc) < _numbers(release.min_glibc):
            return f"Shōgai {release.version} needs a newer version of Ubuntu than this computer has. Update Ubuntu first."
        return None

    def by_hand(self) -> str | None:
        if self.app is None:
            return "This copy of Shōgai was not installed from its Ubuntu package."
        if not PKEXEC.is_file():
            return "Shōgai can't ask for an administrator's password on this computer."
        if self._latest and self._failed("install", self._latest.version):
            reason = (self.dir / "failed").read_text(encoding="utf-8", errors="replace").partition("\n")[2].strip()
            return f"Installing it did not work: {reason[:300]}" if reason else "Installing it did not work."
        return None

    def command(self) -> str | None:
        offer = self.offer
        if offer is None or not self.by_hand() or not self._dmg(offer).is_file():
            return None
        if self.app is None:
            return shlex.join(["sudo", "apt", "install", str(self._dmg(offer))])
        return shlex.join(["sudo", str(PREFIX / "install-update"), str(self._dmg(offer)), str(self.dir / "update.json")])

    def start(self) -> None:
        if self.enabled and self.offer and self._failed("download", self.offer.version):
            self._drop_ready()
            self._dmg(self.offer).unlink(missing_ok=True)
            (self.dir / "failed").unlink(missing_ok=True)
        super().start()
        if self.enabled and not self.offer:
            (self.dir / "update.json").unlink(missing_ok=True)

    def _fetch(self, release: UbuntuRelease) -> Path:
        deb = super()._fetch(release)
        atomic_write(self.dir / "update.json", self._state["feed"])
        return deb

    def _ask(self) -> str:
        try:
            return super()._ask()
        except UpdateError as exc:
            cause = exc.__cause__
            if not isinstance(cause, httpx.HTTPStatusError) or cause.response.status_code != 404:
                raise
            with self._lock:  # an answer all the same: the daily check asks again tomorrow
                self._state["checked_at"] = self._clock().isoformat(timespec="seconds")
                self._save()
            raise UpdateError("The newest release of Shōgai has no Ubuntu package yet. Look again later.") from exc

    def _prepare(self, release: UbuntuRelease, deb: Path) -> None:
        """Put the package in ready/, where the shell takes it, once it is what it was announced as."""
        done = self._run(["/usr/bin/dpkg-deb", "--field", str(deb), "Package", "Version", "Architecture"],
                         capture_output=True, text=True, timeout=60)
        fields = dict(line.split(": ", 1) for line in done.stdout.splitlines() if ": " in line)
        if done.returncode != 0 or fields != {"Package": "shogai", "Version": package_version(release.version),
                                              "Architecture": release.arch}:
            raise UpdateError("The download does not hold the version it was announced as, so it was not installed.")
        with self._lock:
            self._drop_ready()
            ready = self.dir / "ready"
            ready.mkdir()
            try:
                os.link(deb, ready / self.ready_name)
            except OSError:  # a disk without hard links
                shutil.copyfile(deb, ready / self.ready_name)
            atomic_write(ready / "update.json", self._state["feed"])
            atomic_write(ready / "version", f"{release.version}\n")
            self._state["ready"] = release.version
            self._save()

    def open_installer(self, version: str) -> None:
        """Show the checked package in the file manager."""
        deb = self._dmg(self._offered(version))
        if not deb.is_file():
            raise UpdateError(f"Shōgai {version} is not downloaded yet.")
        done = self._run(["/usr/bin/xdg-open", str(deb.parent)], capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise UpdateError(f"The file manager did not open. The package is {deb}.")


def updates_for(settings: Settings) -> Updates:
    return UbuntuUpdates(settings) if sys.platform == "linux" else Updates(settings)
