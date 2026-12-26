"""The developer's side of the app's updates; the app's side is backend/shogai/updates.py and updates_ubuntu.py.

An installed app takes an update only if its update.json is signed with a key the app came with
(backend/shogai/update_keys.txt). The private half of that key is in the developer's login keychain (on Ubuntu, the
login keyring), never in the repository. Whoever has it can put code on every user's computer; whoever loses it can't
update any of them.

  ./scripts/update-key.sh               does this computer have the key, and do the apps built here trust it?
  ./scripts/update-key.sh create        make the key, once: the private half goes into the keychain, the public half
                                        into update_keys.txt (commit it: apps built from then on trust the key)
  ./scripts/update-key.sh export FILE   write the private half to FILE, to keep a copy in a safe place
  ./scripts/update-key.sh import FILE   take it from FILE, to publish from another Mac, or an Ubuntu
                                        package (scripts/publish-ubuntu.sh) from this computer

scripts/publish-release.sh runs `update-feed.py make`, which writes and signs the update.json of a release;
scripts/publish-ubuntu.sh runs `update-feed.py make-ubuntu`, for its update-ubuntu.json. scripts/macos-app.sh checks an
update from end to end with a key of its own (--key and --trust).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from shogai.keychain import KeychainError, key_store
from shogai.updates import APP_ID, KEYS_FILE, Announced, Release, read_feed, read_keys, sign_feed
from shogai.updates_ubuntu import UbuntuRelease, package_version

ACCOUNT = "signing key"
LABEL = "Shōgai: update signing key"


def encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(text: str) -> Ed25519PrivateKey:
    text = text.strip()
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except ValueError:
        sys.exit("That is not an update signing key.")


def public(key: Ed25519PrivateKey) -> str:
    return encode(key.public_key().public_bytes_raw())


def write_private(path: Path, text: str) -> None:
    """A new file only its owner can read."""
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(text + "\n")
    except FileExistsError:
        sys.exit(f"{path} exists already.")


class KeyStore:
    """Where the private key is: the login keychain, or a file for the checks."""

    def __init__(self, file: Path | None):
        self.file = file
        self.keychain = key_store("Shogai updates")

    def get(self) -> Ed25519PrivateKey | None:
        text = self.keychain.get(ACCOUNT) if self.file is None else self.file.read_text() if self.file.exists() else None
        return decode(text) if text else None

    def set(self, key: Ed25519PrivateKey) -> None:
        text = encode(key.private_bytes_raw())
        if self.file is None:
            self.keychain.set(ACCOUNT, text, LABEL)
        else:
            write_private(self.file, text)

    def need(self) -> Ed25519PrivateKey:
        return self.get() or sys.exit("This computer has no update signing key: ./scripts/update-key.sh import FILE, or create.")


def trusted(file: Path) -> list[str]:
    return [encode(key.public_bytes_raw()) for key in read_keys(file)]


def status(store: KeyStore, trust: Path) -> None:
    key, known = store.get(), trusted(trust)
    if key and public(key) in known:
        print(f"This computer has the update signing key, and the apps built here trust it ({public(key)}).")
    elif key:
        sys.exit(f"This computer has an update signing key that {trust.name} does not list. Add this line to it: {public(key)}")
    elif known:
        sys.exit(f"The apps trust a key this computer does not have ({known[0]}): import it from your copy.")
    else:
        sys.exit("There is no update signing key yet: ./scripts/update-key.sh create")


def create(store: KeyStore, trust: Path) -> None:
    if store.get() or trusted(trust):
        sys.exit("There is a key already (./scripts/update-key.sh). Installed apps trust only the key they came with, so "
                 "a second one would cut them off.")
    key = Ed25519PrivateKey.generate()
    store.set(key)
    with trust.open("a", encoding="utf-8") as f:
        f.write(public(key) + "\n")
    print(f"Made the update signing key. Its public half, {public(key)}, is now in {trust}.")
    if store.file is None:
        print("The private half is in this computer's login keychain (“Shogai updates”). Next:\n"
              f"1. Commit {trust.name}: apps built from then on trust the key.\n"
              "2. Keep a copy somewhere safe, such as a password manager: ./scripts/update-key.sh export FILE, then "
              "delete FILE. If the key is lost, nobody's app can update itself any more.")


def common(app: Path, installer: Path, args: argparse.Namespace) -> dict:
    """What update.json and update-ubuntu.json say alike about `installer`, which holds the repository-like `app`."""
    build = dict(line.split("=", 1) for line in (app / "build-info.env").read_text().splitlines() if "=" in line)
    with installer.open("rb") as f:
        sha256 = hashlib.file_digest(f, "sha256").hexdigest()
    return {
        "app": APP_ID,
        "commit": build.get("SHOGAI_COMMIT", ""),
        "published": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "file": installer.name,
        "url": args.url,
        "size": installer.stat().st_size,
        "sha256": sha256,
        "notes": args.notes.read_text(encoding="utf-8").strip() if args.notes else "",
        "page": args.page,
    }


def write_signed(store: KeyStore, app: Path, release: Announced, out: Path) -> None:
    """Sign `release` and read it back as its `app` would."""
    key = store.need()
    keys = read_keys(app / "backend/shogai" / KEYS_FILE.name)
    if public(key) not in [encode(k.public_bytes_raw()) for k in keys]:
        sys.exit(f"The app in {release.file} does not trust this computer's update signing key, so whoever installs it could "
                 "never update again. Commit update_keys.txt with the key (./scripts/update-key.sh) and build it again.")
    feed = sign_feed(release, key)
    assert read_feed(feed, keys, type(release)) == release
    out.write_text(feed, encoding="utf-8")


def make(store: KeyStore, args: argparse.Namespace) -> None:
    """update.json for the DMG `args.dmg`, which holds the app `args.app`."""
    resources = args.app / "Contents/Resources/app"
    with (args.app / "Contents/Info.plist").open("rb") as f:
        info = plistlib.load(f)
    release = Release(
        **common(resources, args.dmg, args),
        version=info["CFBundleShortVersionString"],
        arch="arm64",
        min_macos=info["LSMinimumSystemVersion"],
        unpacked_size=sum(path.lstat().st_size for path in args.app.rglob("*")),
    )
    write_signed(store, resources, release, args.out)


def make_ubuntu(store: KeyStore, args: argparse.Namespace) -> None:
    """update-ubuntu.json for the package `args.deb`; what it says is read from the package itself."""
    def field(name: str) -> str:
        return subprocess.run(["dpkg-deb", "--field", str(args.deb), name], check=True, capture_output=True, text=True).stdout.strip()

    glibc = re.search(r"\blibc6 \(>= (\d+\.\d+)", field("Depends"))
    if field("Package") != "shogai" or not glibc:
        sys.exit(f"{args.deb.name} is not Shōgai's Ubuntu package.")
    with tempfile.TemporaryDirectory() as unpacked:
        subprocess.run(["dpkg-deb", "--extract", str(args.deb), unpacked], check=True)
        app = Path(unpacked) / "opt/shogai/app"
        version = (app / "VERSION").read_text().strip()
        if field("Version") != package_version(version):
            sys.exit(f"The package says version {field('Version')}; the app in it is {version}.")
        release = UbuntuRelease(
            **common(app, args.deb, args),
            version=version,
            system="ubuntu",
            arch=field("Architecture"),
            min_glibc=glibc[1],
            unpacked_size=int(field("Installed-Size")) * 1024,
        )
        write_signed(store, app, release, args.out)


def notes(args: argparse.Namespace) -> None:
    """What's new, as a published update.json says it: the Ubuntu package of a release has the same news."""
    print(read_feed(args.file.read_text(encoding="utf-8"), read_keys()).notes)


def main() -> None:
    parser = argparse.ArgumentParser(prog="update-feed.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    where = argparse.ArgumentParser(add_help=False)
    where.add_argument("--key", type=Path, help="a file with the private key, instead of the keychain (for the checks)")
    commands = parser.add_subparsers(dest="command", required=True)
    keys = commands.add_parser("key", parents=[where], help="the signing key")
    keys.add_argument("action", nargs="?", choices=["status", "create", "export", "import"], default="status")
    keys.add_argument("file", nargs="?", type=Path)
    keys.add_argument("--trust", type=Path, default=KEYS_FILE, help="the list of keys the app trusts")
    feed = commands.add_parser("make", parents=[where], help="write and sign a release's update.json")
    feed.add_argument("--dmg", type=Path, required=True)
    feed.add_argument("--app", type=Path, required=True, help="the Shogai.app in it (mount the DMG)")
    feed.add_argument("--url", required=True, help="where the DMG will be downloaded from")
    feed.add_argument("--page", required=True, help="the release's page")
    feed.add_argument("--notes", type=Path, help="what's new, in Markdown")
    feed.add_argument("--out", type=Path, required=True)
    ubuntu = commands.add_parser("make-ubuntu", parents=[where], help="write and sign a release's update-ubuntu.json")
    ubuntu.add_argument("--deb", type=Path, required=True)
    ubuntu.add_argument("--url", required=True, help="where the package will be downloaded from")
    ubuntu.add_argument("--page", required=True, help="the release's page")
    ubuntu.add_argument("--notes", type=Path, help="what's new, in Markdown")
    ubuntu.add_argument("--out", type=Path, required=True)
    told = commands.add_parser("notes", help="print what's new, from a release's update.json")
    told.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.command == "notes":
        return notes(args)

    store = KeyStore(args.key)
    try:
        if args.command == "make":
            make(store, args)
        elif args.command == "make-ubuntu":
            make_ubuntu(store, args)
        elif args.action == "status":
            status(store, args.trust)
        elif args.action == "create":
            create(store, args.trust)
        elif args.file is None:
            sys.exit(f"Which file? ./scripts/update-key.sh {args.action} FILE")
        elif args.action == "export":
            write_private(args.file, encode(store.need().private_bytes_raw()))
            print(f"Wrote the private key to {args.file}. Put it somewhere safe, then delete the file.")
        else:
            key = decode(args.file.read_text())
            if store.get() and public(store.need()) != public(key):
                sys.exit("This computer has another update signing key already.")
            store.set(key)
            status(store, args.trust)
    except KeychainError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
