"""Updates of the macOS app: find a newer version, download it, check it, and put it ready to install. The Ubuntu app's
are the same up to the install: shogai/updates_ubuntu.py says what differs.

A new version comes out about once a week, as a DMG on GitHub Releases (scripts/publish-release.sh). Installed by hand,
each one means a download, a drag to Applications and macOS's Open Anyway; so the app offers the new version itself.

- Where it looks: `update.json`, published beside the DMG of the latest release (Settings.update_url). It gives that
  release's version, notes, and its DMG's address, size and SHA256, signed with the developer's Ed25519 key. The public
  half ships in the app (update_keys.txt). The app itself is signed ad hoc for now, which says nothing about who made
  it, so this signature is what tells a genuine update from a fake one: a file without it is ignored.
- When: about once a day while the app runs (a switch on the Settings page turns that off), and on Check now. The
  request carries no install id and nothing about the user. Nothing is downloaded until the user asks for it.
- Then: Download fetches the DMG (a stopped download continues where it was), compares its size and SHA256, copies
  Shogai.app out of it and checks the copy's name, version and code signature. The app's shell (desktop/src/update.rs)
  swaps the copy with the installed app when the user restarts, or quits. Where the app can't replace itself, the user
  gets the checked DMG to install by hand.
- Not from source or in Docker, not in offline mode, not with SHOGAI_UPDATE_URL=off, not in a build without a key.

Its folder (SHOGAI_UPDATES_DIR; the app's is ~/Library/Application Support/Shogai/updates) is not in the data folder, so
backups and imports leave it alone:
  state.json  the switch, the last check, the version that ran last, and the last update.json (checked again when read)
  download/   the DMG, or the part of it fetched so far
  staging/    the copy being made
  ready/      Shogai.app, once it has passed every check
  restart     asks the shell for the swap now; the shell writes `failed` and keeps the old app in previous/
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform
import plistlib
import re
import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from tenacity import Retrying, retry_if_exception_type, sleep_using_event, stop_after_attempt, wait_exponential

from .config import PROJECT_DIR, VERSION, Settings
from .store import atomic_write

log = logging.getLogger("shogai")

APP_ID = "app.shogai.Shogai"
APP_NAME = "Shogai.app"
KEYS_FILE = Path(__file__).with_name("update_keys.txt")
SIGNED_AS = b"shogai-update-v1\n"  # signed together with the text, so a signature made for anything else never fits
MAX_FEED_BYTES = 256 * 1024
MARGIN = 200 * 1024 * 1024  # free disk space kept beyond what the update needs
CHECK_EVERY = timedelta(hours=24)
FIRST_LOOK_S = 20.0  # after the server starts, so a check never slows down the launch…
LOOK_EVERY_S = 900.0  # …then this often: is a check due? Also how soon a failed one is tried again.
STOP_WAIT_S = 30.0
VERSION_PATTERN = r"^\d{1,6}\.\d{1,6}\.\d{1,6}(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$"


class UpdateError(RuntimeError):
    """Checking, downloading or installing failed; the message is for the user."""


class _Stopped(Exception):
    """The user, or the end of the server, stopped the download."""


class Announced(BaseModel):
    """What the app's signed file says about a release. Written by scripts/update-feed.py; a later one may say more."""

    model_config = ConfigDict(frozen=True, strict=True, extra="ignore")
    app: Literal["app.shogai.Shogai"]
    version: str = Field(pattern=VERSION_PATTERN, max_length=60)
    commit: str = Field(max_length=60)
    published: str = Field(max_length=40)  # ISO 8601
    file: str
    url: str = Field(pattern=r"^(https://|http://127\.0\.0\.1:)", max_length=2000)
    size: int = Field(gt=0, le=4 * 1024**3)
    unpacked_size: int = Field(gt=0, le=16 * 1024**3)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    notes: str = Field(default="", max_length=50_000)  # Markdown
    page: str = Field(pattern=r"^https://", max_length=2000)


class Release(Announced):
    """update.json: the Mac app's."""

    arch: Literal["arm64"]
    min_macos: str = Field(pattern=r"^\d{1,3}(\.\d{1,3}){0,2}$")
    file: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*\.dmg$", max_length=120)


def version_key(version: str) -> tuple:
    """Sorts versions as semver does: 0.9.0 < 0.10.0-beta.2 < 0.10.0-beta.10 < 0.10.0."""
    if not re.fullmatch(VERSION_PATTERN, version):
        raise ValueError(f"{version!r} is not a version.")
    numbers, _, pre = version.partition("-")
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")) if pre else ()
    return (*map(int, numbers.split(".")), not pre, parts)


def is_newer(version: str, than: str) -> bool:
    try:
        return version_key(version) > version_key(than)
    except ValueError:  # an unreadable VERSION: offer nothing rather than the wrong thing
        return False


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def read_keys(path: Path = KEYS_FILE) -> list[Ed25519PublicKey]:
    """The public keys this build trusts; none in a build nobody made a key for."""
    try:
        lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return []
    return [Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(line + "=" * (-len(line) % 4)))
            for line in lines if line and not line.startswith("#")]


def sign_feed(release: Announced, key: Ed25519PrivateKey) -> str:
    """The update.json that announces `release` (for scripts/update-feed.py and the tests; the app only reads them)."""
    signed = release.model_dump_json()
    signature = base64.b64encode(key.sign(SIGNED_AS + signed.encode())).decode()
    return json.dumps({"signed": signed, "signature": signature}, indent=2) + "\n"


def read_feed(text: str, keys: list[Ed25519PublicKey], kind: type[Announced] = Release) -> Any:
    """The release, of this `kind`, that an update.json announces. UpdateError unless one of `keys` signed it."""
    try:
        envelope = json.loads(text)
        signed, signature = envelope["signed"].encode(), base64.b64decode(envelope["signature"], validate=True)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise UpdateError("The update information on GitHub can't be read. Try again later.") from exc
    if not any(_signed_by(key, signature, signed) for key in keys):
        raise UpdateError("The update information on GitHub is not signed by Shōgai's developer, so it was ignored.")
    try:
        return kind.model_validate_json(signed)
    except ValidationError as exc:
        raise UpdateError("This version of Shōgai can't read the update information. Download the newest version from "
                          "Shōgai's page.") from exc


def _signed_by(key: Ed25519PublicKey, signature: bytes, signed: bytes) -> bool:
    try:
        key.verify(signature, SIGNED_AS + signed)
        return True
    except InvalidSignature:
        return False


def running_app() -> Path | None:
    """The .app this server runs from (its code is in Shogai.app/Contents/Resources/app), or None from source."""
    bundle = (PROJECT_DIR / "../../..").resolve()
    return bundle if bundle.suffix == ".app" and (bundle / "Contents/Info.plist").is_file() else None


def _explain(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"GitHub answered with an error (HTTP {exc.response.status_code}). Try again later."
    return "GitHub could not be reached. Check the internet connection, then try again."


class Updates:
    kind: type[Announced] = Release  # what the app's file announces
    ready_name = APP_NAME  # in ready/

    def __init__(self, settings: Settings, *, keys: list[Ed25519PublicKey] | None = None,
                 app: Path | None = None, transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None, macos: str | None = None, retry_wait: Any = None,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        self.dir = settings.updates_dir or settings.data_dir.parent / "updates"
        self.url = settings.update_url if settings.desktop and not settings.offline else None
        self.keys = (read_keys() if keys is None else keys) if self.url else []
        self.app = app or running_app()
        self._transport = transport
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._macos = macos or platform.mac_ver()[0]
        self._wait = retry_wait if retry_wait is not None else wait_exponential(multiplier=1, min=1, max=20)
        self._run = run
        self._lock = threading.RLock()
        self._checking = threading.Lock()
        self._cancel = threading.Event()  # stops the download
        self._ended = threading.Event()  # stops the daily check
        self._worker: threading.Thread | None = None
        self._stage = "downloading"  # what the worker is doing: downloading | preparing
        self._done = 0
        self._error: str | None = None
        self._latest: Release | None = None  # what the last update.json announced, newer than this version or not
        self._state = self._load() if self.enabled else {}

    # ------------------------------------------------------------------ state
    @property
    def enabled(self) -> bool:
        return bool(self.url and self.keys)

    @property
    def auto(self) -> bool:
        return self._state["auto"]

    def _load(self) -> dict[str, Any]:
        state: dict[str, Any] = {"auto": True, "checked_at": None, "version": None, "updated_from": None,
                                 "ready": None, "feed": None}
        try:
            saved = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if isinstance(saved, dict):
            state.update({key: saved[key] for key in state if key in saved})
        state["auto"] = state["auto"] is not False
        try:
            self._latest = read_feed(state["feed"], self.keys, self.kind) if state["feed"] else None
        except UpdateError:  # signed with a key this version no longer trusts
            state["feed"] = None
        return state

    def _save(self) -> None:
        atomic_write(self.dir / "state.json", json.dumps(self._state, indent=2, ensure_ascii=False) + "\n")

    def set_auto(self, on: bool) -> None:
        with self._lock:
            self._state["auto"] = on
            self._save()

    # -------------------------------------------------------------- the offer
    @property
    def offer(self) -> Release | None:
        """The latest release, when it is newer than this version."""
        return self._latest if self._latest and is_newer(self._latest.version, VERSION) else None

    def _failed(self, step: str, version: str) -> bool:
        """Did the shell report that `version` failed to "install" (the swap) or to "start" (and was taken back)?"""
        try:
            return (self.dir / "failed").read_text(encoding="utf-8").split()[:2] == [step, version]
        except OSError:
            return False

    def _problem(self, release: Release) -> str | None:
        """Why this Mac can't have this release, in words for the user."""
        if _numbers(self._macos) < _numbers(release.min_macos):
            return (f"Shōgai {release.version} needs macOS {release.min_macos} or later, and this Mac has "
                    f"{self._macos}. Update macOS first.")
        if self._failed("start", release.version):
            return (f"Shōgai {release.version} did not start on this Mac, so version {VERSION} was put back. "
                    "The next version will be offered here when it is out.")
        return None

    def by_hand(self) -> str | None:
        """Why the app can't replace itself, in words for the user, who then installs from the DMG; None when it can."""
        app = self.app
        if app is None:
            return "This copy of Shōgai does not run as an app."
        if "/AppTranslocation/" in str(app):
            return ("Shōgai was opened outside the Applications folder, so macOS runs it from a temporary copy that "
                    "can't be replaced.")
        folder = app.parent
        if not os.access(folder, os.W_OK) or not os.access(app, os.W_OK):
            return "Your account on this Mac may not change the folder Shōgai is in."
        if folder.stat().st_dev != self._existing(self.dir).stat().st_dev:
            return "Shōgai is on another disk than your home folder."
        if self._latest and self._failed("install", self._latest.version):
            return "macOS did not let Shōgai replace itself."
        return None

    @staticmethod
    def _existing(path: Path) -> Path:
        while not path.exists():
            path = path.parent
        return path

    def _dmg(self, release: Release) -> Path:
        return self.dir / "download" / release.file

    def _is_ready(self, release: Release) -> bool:
        if self.by_hand():
            return self._dmg(release).is_file()  # it has this name only once it is complete and checked
        return self._state["ready"] == release.version and (self.dir / "ready" / self.ready_name).exists()

    def command(self) -> str | None:
        """What to type to install the download by hand, where that is how it is done."""
        return None

    def busy(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def phase(self) -> str:
        """none | available | downloading | preparing | ready | failed"""
        with self._lock:
            offer = self.offer
            if offer is None:
                return "none"
            if self.busy():
                return self._stage
            if self._is_ready(offer):
                return "ready"
            return "failed" if self._error else "available"

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            offer, phase = self.offer, self.phase()
            current = self._latest if self._latest and self._latest.version == VERSION else None
            return {
                "version": VERSION,
                "auto": self.auto,
                "checked_at": self._state["checked_at"],
                "phase": phase,
                "offer": {**offer.model_dump(include={"version", "published", "notes", "page", "size"}),
                          "problem": self._problem(offer)} if offer else None,
                "done_bytes": self._fetched(offer) if offer else 0,
                "error": self._error if phase == "failed" else None,
                "by_hand": self.by_hand() if offer else None,
                "command": self.command(),
                "updated_from": self._state["updated_from"],  # until the user has seen it
                "notes": current.notes if current else None,  # of the version that runs
                "page": current.page if current else None,
            }

    def _fetched(self, release: Release) -> int:
        if self.busy():
            return self._done
        for path in (self._dmg(release), self._part(release)):
            if path.is_file():
                return path.stat().st_size
        return 0

    def seen(self) -> None:
        """The user has seen that the app was updated."""
        with self._lock:
            self._state["updated_from"] = None
            self._save()

    # -------------------------------------------------------------- the check
    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, timeout=httpx.Timeout(15.0, read=30.0), follow_redirects=True,
                            headers={"User-Agent": f"Shogai/{VERSION}", "Accept-Encoding": "identity"})

    def check(self) -> None:
        """Ask GitHub for the latest version now. UpdateError when that fails; what was known then stays."""
        with self._checking:
            if self.busy():  # a new offer must not replace the one being downloaded
                return
            text = self._ask()
            latest = read_feed(text, self.keys, self.kind)
            with self._lock:
                self._latest, self._error = latest, None
                self._state.update(feed=text, checked_at=self._clock().isoformat(timespec="seconds"))
                ready = self._state["ready"]
                if ready and is_newer(ready, latest.version):  # that release was withdrawn: don't install it on quit
                    self._drop_ready()
                self._save()
            log.warning("Updates: %s", f"Shōgai {latest.version} is out." if self.offer else "no newer version.")

    def _ask(self) -> str:
        body = b""
        try:
            with self._client() as client, client.stream("GET", self.url or "") as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_FEED_BYTES:
                        raise UpdateError("The update information on GitHub can't be read. Try again later.")
        except httpx.HTTPError as exc:
            raise UpdateError(_explain(exc)) from exc
        return body.decode("utf-8", errors="replace")

    def check_if_due(self) -> None:
        """Check when the daily check is on and the last one was a day ago or more. A failure waits for the next look."""
        if not self.auto or self.busy():
            return
        try:
            since = self._clock() - datetime.fromisoformat(self._state["checked_at"])
        except (TypeError, ValueError):  # never checked
            since = CHECK_EVERY
        if timedelta(0) <= since < CHECK_EVERY:
            return
        try:
            self.check()
        except (UpdateError, OSError) as exc:
            log.warning("Updates: %s", exc)

    # ----------------------------------------------------------- the download
    def start_download(self, version: str) -> None:
        """Fetch and check `version` in the background; returns at once."""
        with self._lock:
            offer = self._offered(version)
            if self.busy() or self._is_ready(offer):
                return
            problem = self._problem(offer)
            if problem:
                raise UpdateError(problem)
            self._error, self._stage, self._done = None, "downloading", 0
            self._cancel.clear()
            self._worker = threading.Thread(target=self._work, args=(offer,), name="update", daemon=True)
            self._worker.start()

    def _offered(self, version: str) -> Release:
        offer = self.offer
        if offer is None or offer.version != version:
            raise UpdateError(f"Shōgai {version} is no longer the newest version. Check for updates again.")
        return offer

    def stop_download(self) -> None:
        """Stop the download; what it fetched stays, and the next one continues from there."""
        self._cancel.set()
        if self._worker is not None:
            self._worker.join(STOP_WAIT_S)

    def _work(self, release: Release) -> None:
        try:
            dmg = self._fetch(release)
            if not self.by_hand():
                self._stage = "preparing"
                try:
                    self._prepare(release, dmg)
                except UpdateError:  # the next try starts from a fresh download
                    dmg.unlink(missing_ok=True)
                    raise
            log.warning("Updates: Shōgai %s is ready to install.", release.version)
        except _Stopped:
            log.warning("Updates: the download was stopped.")
        except UpdateError as exc:
            log.warning("Updates: %s", exc)
            self._error = str(exc)
        except Exception as exc:  # noqa: BLE001: say so in the app instead of an endless progress bar
            log.warning("Updates: preparing the update failed.", exc_info=True)
            self._error = f"The update could not be prepared ({type(exc).__name__}). Try again."

    def _part(self, release: Release) -> Path:
        return self._dmg(release).with_name(f"{release.file}.part")

    def _fetch(self, release: Release) -> Path:
        """The release's DMG, checked against the SHA256 its signed update.json gives."""
        dmg, part = self._dmg(release), self._part(release)
        dmg.parent.mkdir(parents=True, exist_ok=True)
        for other in set(dmg.parent.iterdir()) - {dmg, part}:  # other versions' downloads
            other.unlink()
        if dmg.is_file():
            return dmg
        have = part.stat().st_size if part.is_file() else 0
        needed = release.size - have + release.unpacked_size + MARGIN
        free = shutil.disk_usage(dmg.parent).free
        if free < needed:
            raise UpdateError(f"Not enough free disk space: the update needs {needed / 1e6:.0f} MB, and "
                              f"{free / 1e6:.0f} MB is free.")
        retrying = Retrying(stop=stop_after_attempt(4), wait=self._wait, sleep=sleep_using_event(self._cancel),
                            retry=retry_if_exception_type(httpx.TransportError), reraise=True)
        try:
            digest = retrying(self._fetch_rest, release, part)
        except httpx.HTTPError as exc:
            raise UpdateError(_explain(exc)) from exc
        if digest != release.sha256:
            part.unlink()
            raise UpdateError("The download did not match the published update, so it was deleted. Try again.")
        part.replace(dmg)
        return dmg

    def _fetch_rest(self, release: Release, part: Path) -> str:
        """Fetch what `part` still lacks; the SHA256 of the whole."""
        if self._cancel.is_set():
            raise _Stopped
        digest = hashlib.sha256()
        self._done = 0
        if part.is_file():
            with part.open("rb") as f:
                while chunk := f.read(1 << 20):
                    digest.update(chunk)
                    self._done += len(chunk)
        if self._done >= release.size:
            return digest.hexdigest()
        headers = {"Range": f"bytes={self._done}-"} if self._done else {}
        with self._client() as client, client.stream("GET", release.url, headers=headers) as response:
            response.raise_for_status()
            if self._done and response.status_code != 206:  # the server sends the file from its start
                digest, self._done = hashlib.sha256(), 0
            with part.open("ab" if self._done else "wb") as f:
                for chunk in response.iter_bytes(1 << 16):
                    if self._cancel.is_set():
                        raise _Stopped
                    f.write(chunk)
                    digest.update(chunk)
                    self._done += len(chunk)
                    if self._done > release.size:  # not the file that was announced: the SHA256 says so too
                        break
        return digest.hexdigest()

    # ------------------------------------------------------------ the new app
    def _prepare(self, release: Release, dmg: Path) -> None:
        """Copy Shogai.app out of the DMG to ready/, where the shell takes it, once the copy passes every check."""
        staging = self.dir / "staging"
        mount, copy = staging / "dmg", staging / APP_NAME
        self._clear_staging()
        mount.mkdir(parents=True)
        self._tool("/usr/bin/hdiutil", "attach", "-quiet", "-readonly", "-nobrowse", "-noautoopen", "-noverify",
                   "-mountpoint", mount, dmg)
        try:
            self._tool("/usr/bin/ditto", mount / APP_NAME, copy)
        finally:
            self._unmount(mount)
        with (copy / "Contents/Info.plist").open("rb") as f:
            info = plistlib.load(f)
        if (info.get("CFBundleIdentifier"), info.get("CFBundleShortVersionString")) != (APP_ID, release.version):
            raise UpdateError("The download does not hold the version it was announced as, so it was not installed.")
        self._tool("/usr/bin/codesign", "--verify", "--strict", "--deep", copy)
        with self._lock:
            self._drop_ready()
            (self.dir / "ready").mkdir()
            copy.rename(self.dir / "ready" / APP_NAME)
            self._state["ready"] = release.version
            self._save()
        self._clear_staging()

    def _tool(self, *command: str | Path) -> None:
        if self._cancel.is_set():
            raise _Stopped
        done = self._run([str(part) for part in command], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         timeout=600)
        if done.returncode != 0:
            name = Path(command[0]).name
            log.warning("Updates: %s failed (exit %d): %s", name, done.returncode, done.stderr.strip()[-500:])
            raise UpdateError(f"The update could not be unpacked ({name} failed). Try again.")

    def _unmount(self, mount: Path) -> None:
        for how in ([], ["-force"]):  # -force: Spotlight or a virus scanner may still be reading
            done = self._run(["/usr/bin/hdiutil", "detach", "-quiet", *how, str(mount)], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=60)
            if done.returncode == 0:
                return
        log.warning("Updates: could not eject the update's disk image.")

    def _clear_staging(self) -> None:
        staging = self.dir / "staging"
        if os.path.ismount(staging / "dmg"):  # left by a server that was killed
            self._unmount(staging / "dmg")
        shutil.rmtree(staging, ignore_errors=True)

    def _drop_ready(self) -> None:
        shutil.rmtree(self.dir / "ready", ignore_errors=True)
        self._state["ready"] = None

    # ------------------------------------------------------------ the install
    def restart(self, version: str) -> None:
        """Ask the shell to stop this server, put the new version in place and open it."""
        with self._lock:
            if self.by_hand() or not self._is_ready(self._offered(version)):
                raise UpdateError(f"Shōgai {version} is not ready to install yet.")
            atomic_write(self.dir / "restart", f"{version}\n")

    def open_installer(self, version: str) -> None:
        """Open the checked DMG in the Finder, for an app that can't replace itself."""
        dmg = self._dmg(self._offered(version))
        if not dmg.is_file():
            raise UpdateError(f"Shōgai {version} is not downloaded yet.")
        self._tool("/usr/bin/open", dmg)

    # -------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Note which version runs, tidy up after the last update, and begin the daily check."""
        if not self.enabled:
            return
        with self._lock:
            before = self._state["version"]
            if before != VERSION:
                self._state["updated_from"] = before if before and is_newer(VERSION, before) else None
                self._state["version"] = VERSION
            if self._state["ready"] and not is_newer(self._state["ready"], VERSION):
                self._drop_ready()  # it is installed
            self._clear_staging()
            offer = self.offer
            keep = {self._dmg(offer), self._part(offer)} if offer else set()
            if (self.dir / "download").is_dir():
                for path in set((self.dir / "download").iterdir()) - keep:
                    path.unlink()
            self._save()
        self._ended.clear()
        threading.Thread(target=self._look, name="update-check", daemon=True).start()

    def _look(self) -> None:
        wait = FIRST_LOOK_S
        while not self._ended.wait(wait):
            self.check_if_due()
            wait = LOOK_EVERY_S

    def stop(self) -> None:
        self._ended.set()
        self.stop_download()
