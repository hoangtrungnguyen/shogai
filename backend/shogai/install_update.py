"""Installs a new version of the Ubuntu app. Runs as root, after Ubuntu has asked for an administrator's password.

    pkexec /opt/shogai/install-update PACKAGE.deb UPDATE.json

/opt/shogai/install-update runs this module with the installed app's own Python; both belong to root. The two files come
from a folder that any program of the user's can write to, so nothing about them is taken on trust: UPDATE.json must be
signed with a key the installed app came with, and announce a newer version of Shōgai for Ubuntu; the package is copied
to a folder only root can write to, and that copy must be the file the signature is about. So the password lets a genuine
newer Shōgai in, and nothing else. apt then installs the copy, with any package it newly needs.

Exits with 0 and the version, or says on standard error, in one line for the user, why it did not install it. The exit
status is then 65 when the files are not the published ones (the app downloads them again), 75 when trying again later
may help, else 1. By hand it is the same command with sudo in place of pkexec: never `sudo apt install`, which would take
whatever file is there.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO

from .config import VERSION
from .updates import MAX_FEED_BYTES, UpdateError, is_newer, read_feed, read_keys
from .updates_ubuntu import UbuntuRelease, package_version

FAILED, NOT_PUBLISHED, TRY_LATER = 1, 65, 75
MARGIN = 100 * 1024 * 1024  # free disk space left beyond the package and what is in it
WORK = Path("/var/tmp")
# Nothing of the user's environment, which pkexec clears anyway.
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive",
       "NEEDRESTART_SUSPEND": "1"}


class NotInstalled(Exception):
    def __init__(self, reason: str, status: int = FAILED):
        super().__init__(reason)
        self.status = status


def open_plain(path: Path) -> BinaryIO:
    """An ordinary file, opened for reading: not a link, a pipe that never ends or a device."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise NotInstalled("The downloaded update is not there any more. Download it again.", NOT_PUBLISHED) from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise NotInstalled("The downloaded update is not a file. Download it again.", NOT_PUBLISHED)
    return os.fdopen(fd, "rb")


def announced(path: Path) -> UbuntuRelease:
    with open_plain(path) as f:
        text = f.read(MAX_FEED_BYTES + 1)
    try:
        release = read_feed(text.decode("utf-8", errors="replace"), read_keys(), UbuntuRelease)
    except UpdateError as exc:
        raise NotInstalled(str(exc), NOT_PUBLISHED) from exc
    if not is_newer(release.version, VERSION):
        raise NotInstalled(f"Shōgai {release.version} is not newer than {VERSION}, which is installed.", NOT_PUBLISHED)
    return release


def take(source: Path, release: UbuntuRelease, target: Path) -> None:
    """Copy the package to `target`; what counts is the copy, which must be the announced file."""
    digest, left = hashlib.sha256(), release.size + 1
    with open_plain(source) as f, target.open("xb") as out:
        while chunk := f.read(min(left, 1 << 20)):
            digest.update(chunk)
            out.write(chunk)
            left -= len(chunk)
    if left != 1 or digest.hexdigest() != release.sha256:
        raise NotInstalled("The downloaded package is not the published one, so it was not installed. Download it again.",
                           NOT_PUBLISHED)


def apt_install(package: Path) -> None:
    done = subprocess.run(
        ["/usr/bin/apt-get", "install", "--yes", "--no-remove", "-o", "DPkg::Lock::Timeout=60", str(package)],
        env=ENV, cwd="/", stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
    if done.returncode == 0:
        return
    errors = [line.removeprefix("E: ").strip() for line in done.stderr.splitlines() if line.startswith("E: ")]
    if any("Could not get lock" in e or "Unable to acquire" in e for e in errors):
        raise NotInstalled("Another program is installing software. Try again in a few minutes.", TRY_LATER)
    if any("Failed to fetch" in e or "Unable to fetch" in e for e in errors):
        raise NotInstalled("A package it needs could not be downloaded. Check the internet connection, then try again.",
                           TRY_LATER)
    raise NotInstalled(f"apt said: {errors[-1] if errors else f'exit status {done.returncode}'}")


def install(package: Path, feed: Path) -> str:
    release = announced(feed)
    needed, free = release.size + release.unpacked_size + MARGIN, shutil.disk_usage("/opt").free
    if free < needed:
        raise NotInstalled(f"Not enough free disk space: installing it needs {needed / 1e6:.0f} MB, and "
                           f"{free / 1e6:.0f} MB is free.", TRY_LATER)
    with tempfile.TemporaryDirectory(prefix="shogai-update-", dir=WORK) as work:
        os.chmod(work, 0o755)  # apt reads it as another user
        copy = Path(work) / release.file
        take(package, release, copy)
        apt_install(copy)
    now = subprocess.run(["/usr/bin/dpkg-query", "--show", "--showformat=${Version}", "shogai"], env=ENV,
                         capture_output=True, text=True).stdout
    if now != package_version(release.version):
        raise NotInstalled(f"apt finished, but the installed version is {now or 'unknown'}.")
    return release.version


def main(argv: list[str]) -> int:
    os.umask(0o022)
    if len(argv) != 2 or os.geteuid() != 0:
        print("Shōgai runs this to install an update: pkexec /opt/shogai/install-update PACKAGE UPDATE.json", file=sys.stderr)
        return FAILED
    try:
        print(install(Path(argv[0]), Path(argv[1])))
    except NotInstalled as exc:
        print(exc, file=sys.stderr)
        return exc.status
    except OSError as exc:
        print(f"The update could not be installed ({exc.strerror or type(exc).__name__}).", file=sys.stderr)
        return FAILED
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
