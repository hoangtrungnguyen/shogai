"""Back up the data folder, copy it elsewhere, and import another data folder in its place (TSK-009.4).

The macOS app keeps its data in ~/Library/Application Support/Shogai/data, outside the app, so updates and
reinstalls leave it alone. To bring in the data of a source checkout or a Docker install (their data/ folder), the
app's File > Import Data Folder… stops the server and runs `python -m shogai import FOLDER`, which loses nothing:

1. the current data is archived first (backups/<time>-before-import.tar.gz) and the archive is read back;
2. FOLDER is copied next to the data folder, and every file of the copy is compared with its original;
3. only then the copy takes the data folder's place, in one rename. A failure before that changes nothing.

To keep the data somewhere else, the app's File > Change Data Folder… runs `python -m shogai copy FOLDER`: FOLDER must
be new or empty, every file of the copy is compared with its original, and the data folder stays as it is.

Archives have the layout and names of scripts/docker.sh's backups, so `./scripts/docker.sh restore` reads them too.
Rebuildable caches (.cache, .tmp) are left out of all three.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import shutil
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .config import Settings

SKIPPED = {".cache", ".tmp", ".shogai.lock"}  # top level only: previews and temporary files, rebuilt when needed
LOCK = ".shogai.lock"
COPYING = ".shogai-copy"  # in the new folder while a copy is under way; what a stopped one left is cleared by the next
IGNORED = {".DS_Store", ".localized", COPYING}  # a folder with only these is empty (as desktop/src/data_folder.rs)
MARGIN = 100 * 1024 * 1024  # free space kept beyond what a copy or a backup needs


class DataFolderError(RuntimeError):
    pass


@dataclass
class Contents:
    people: int
    files: int
    size: int

    def describe(self) -> str:
        people = f"{self.people} {'person' if self.people == 1 else 'people'}"
        return f"{people} ({self.files} {'file' if self.files == 1 else 'files'}, {_megabytes(self.size)})"


def _megabytes(size: int) -> str:
    return f"{size / 1e6:.1f} MB" if size < 10e6 else f"{size / 1e6:.0f} MB"


def _files(root: Path):
    """(path relative to root, path) of every file and link under root, skipped top-level entries left out."""
    for top in sorted(root.iterdir()) if root.is_dir() else []:
        if top.name in SKIPPED:
            continue
        if top.is_dir() and not top.is_symlink():
            for folder, dirs, names in os.walk(top):
                dirs.sort()
                for name in sorted(names) + [d for d in dirs if (Path(folder) / d).is_symlink()]:
                    path = Path(folder) / name
                    yield path.relative_to(root), path
        else:
            yield top.relative_to(root), top


def contents(root: Path) -> Contents:
    files = size = 0
    for _, path in _files(root):
        files += 1
        size += path.lstat().st_size
    people_dir = root / "people"
    people = sum(1 for p in people_dir.iterdir() if p.is_dir() and not p.name.startswith(".")) \
        if people_dir.is_dir() else 0
    return Contents(people, files, size)


def find_data(folder: Path) -> Path:
    """The data folder the user means: `folder`, or its data/ when they picked a source checkout."""
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise DataFolderError(f"{folder} is not a folder.")
    if (folder / "people").is_dir():
        return folder
    if (folder / "data" / "people").is_dir():
        return folder / "data"
    raise DataFolderError(
        f"{folder} is not a Shōgai data folder: it has no people folder. Choose the folder with people/ in it "
        "(data/ in a source checkout or a Docker install). To sort loose files into people first: "
        "python -m shogai organize FOLDER NEW_FOLDER."
    )


def hold_lock(data_dir: Path) -> int:
    """Lock the data folder until this process ends (the app's server holds it, and so does an import). Raises
    DataFolderError if another process holds it."""
    data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(data_dir / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise DataFolderError(f"Another Shōgai is using {data_dir}: quit it first.") from None
    return fd


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _existing(folder: Path) -> Path:
    while not folder.exists():
        folder = folder.parent
    return folder


def _need_space(folder: Path, need: int, what: str) -> None:
    free = shutil.disk_usage(_existing(folder)).free
    if free < need + MARGIN:
        raise DataFolderError(
            f"Not enough free disk space for {what}: it needs about {_megabytes(need + MARGIN)}, and "
            f"{_megabytes(free)} is free on the disk of {folder}. Nothing was changed."
        )


def backup(data_dir: Path, backups: Path, label: str) -> Path:
    """Archive data_dir into backups/<time>-<label>.tar.gz (readable only by you) and read the archive back. Returns
    its path."""
    entries = list(_files(data_dir))
    _need_space(backups, sum(p.lstat().st_size for _, p in entries), "a backup")
    backups.mkdir(parents=True, exist_ok=True)
    os.chmod(backups, 0o700)
    archive = backups / f"{_stamp()}-{label}.tar.gz"
    partial = archive.with_name(f".{archive.name}.partial")
    try:
        with tarfile.open(partial, "w:gz", compresslevel=6) as tar:
            for relative, path in entries:
                tar.add(path, arcname=f"./{relative}", recursive=False)
        os.chmod(partial, 0o600)
        with tarfile.open(partial, "r:gz") as tar:  # a hard or symbolic link is stored without its size
            stored = {m.name: m.size if m.isreg() else None for m in tar.getmembers() if not m.isdir()}
        expected = {f"./{r}": p.lstat().st_size for r, p in entries}
        if stored.keys() != expected.keys() or any(
                size is not None and size != expected[name] for name, size in stored.items()):
            raise DataFolderError(f"The backup {archive.name} did not read back complete. Nothing was changed.")
        partial.rename(archive)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return archive


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def _verify_copy(source: Path, copy: Path) -> None:
    for relative, original in _files(source):
        twin = copy / relative
        if original.is_symlink():
            same = twin.is_symlink() and os.readlink(twin) == os.readlink(original)
        else:
            same = (twin.is_file() and not twin.is_symlink()
                    and twin.stat().st_size == original.stat().st_size and _digest(twin) == _digest(original))
        if not same:  # the file is not named: messages reach the app's log, and folder names are people's names
            raise DataFolderError("A copied file differs from its original: is a Shōgai still running on that folder? "
                                  "Quit it and try again. Nothing was changed.")


def _copy(source: Path, copy: Path) -> None:
    """Copy the data folder source to copy (which must not exist), readable only by you, and compare every file."""
    try:
        shutil.copytree(source, copy, symlinks=True,
                        ignore=lambda folder, names: SKIPPED & set(names) if Path(folder) == source else set())
    except shutil.Error as exc:  # its message lists every file, and folder names are people's names
        count = len(exc.args[0])
        raise DataFolderError(f"{count} {'file' if count == 1 else 'files'} could not be copied: check that you can "
                              f"read {source} and write to the disk of {copy.parent}. Nothing was changed.") from None
    _verify_copy(source, copy)
    os.chmod(copy, 0o700)  # personal data: readable only by you


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


@dataclass
class Imported:
    source: Path
    data_dir: Path
    contents: Contents
    backup: Path | None
    replaced: Contents | None

    def report(self) -> str:
        lines = [f"Imported {self.contents.describe()} from {self.source}."]
        if self.backup:
            lines.append(f"The {self.replaced.describe() if self.replaced else 'data'} it replaced "
                         f"{'is' if self.replaced and self.replaced.people == 1 else 'are'} backed up in {self.backup}.")
        return "\n".join(lines)


def import_data(folder: Path, data_dir: Path, backups: Path) -> Imported:
    """Replace data_dir with a verified copy of the data folder `folder`, after backing data_dir up."""
    source = find_data(folder)
    data_dir = data_dir.expanduser().resolve()
    backups = backups.expanduser().resolve()
    if _inside(source, data_dir) or _inside(data_dir, source):
        raise DataFolderError(f"{source} is this Shōgai's own data folder (or inside it): nothing to import.")
    if _inside(backups, source):
        raise DataFolderError(f"The backups folder {backups} is inside {source}: set SHOGAI_BACKUP_PATH elsewhere.")
    lock = hold_lock(data_dir)
    try:
        incoming = contents(source)
        current = contents(data_dir)
        if incoming.files == 0:
            raise DataFolderError(f"{source} has no files: nothing to import.")
        same_disk = os.stat(_existing(backups)).st_dev == os.stat(data_dir).st_dev
        _need_space(data_dir.parent, incoming.size + (current.size if same_disk else 0), "the backup and the copy")
        archive = backup(data_dir, backups, "before-import") if current.files else None

        stamp = _stamp()
        staging = data_dir.parent / f".{data_dir.name}.import-{stamp}"
        try:
            _copy(source, staging)
            replaced = data_dir.parent / f".{data_dir.name}.replaced-{stamp}"
            data_dir.rename(replaced)
            try:
                staging.rename(data_dir)
            except BaseException:
                replaced.rename(data_dir)
                raise
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        shutil.rmtree(replaced, ignore_errors=True)  # it is in the archive, read back above
        return Imported(source, data_dir, incoming, archive, current if archive else None)
    finally:
        os.close(lock)


def copy_data(data_dir: Path, folder: Path) -> Contents:
    """Copy data_dir into folder, which must be new or empty, and verify the copy. data_dir is left as it is."""
    data_dir = data_dir.expanduser().resolve()
    folder = folder.expanduser().resolve()
    if not data_dir.is_dir():  # hold_lock would create it
        raise DataFolderError(f"The data folder {data_dir} is not there: nothing to copy.")
    if _inside(folder, data_dir):
        raise DataFolderError(f"{folder} is inside the data folder {data_dir}: choose a folder outside it.")
    if folder.exists() and not folder.is_dir():
        raise DataFolderError(f"{folder} is not a folder.")
    if folder.is_dir() and any(entry.name not in IGNORED for entry in folder.iterdir()):
        raise DataFolderError(f"{folder} is not empty: choose a new or empty folder.")
    lock = hold_lock(data_dir)
    try:
        copied = contents(data_dir)
        _need_space(folder, copied.size, "the copy")
        folder.mkdir(parents=True, exist_ok=True)
        staging = folder / COPYING
        shutil.rmtree(staging, ignore_errors=True)
        moved: list[Path] = []
        try:
            _copy(data_dir, staging)
            (staging / "people").mkdir(exist_ok=True)  # what makes it a Shōgai data folder, even with nobody in it
            # people/ last: a copy stopped half-way is not taken for a data folder.
            for entry in sorted(staging.iterdir(), key=lambda e: (e.name == "people", e.name)):
                moved.append(entry.rename(folder / entry.name))
            staging.rmdir()
            os.chmod(folder, 0o700)
        except BaseException:
            for entry in reversed(moved):
                shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return copied
    finally:
        os.close(lock)


def cli(argv: list[str]) -> int:
    """`python -m shogai import FOLDER`, `copy FOLDER` and `backup`, for the data folder of the settings in use; and
    `organize FOLDER NEW_FOLDER` (shogai.organize)."""
    from .config import load_settings

    parser = argparse.ArgumentParser(prog="python -m shogai")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("import", help="replace the data folder with a copy of FOLDER, after a backup")
    one.add_argument("folder", type=Path, help="a Shōgai data folder (the one with people/ in it)")
    other = commands.add_parser("copy", help="copy the data folder into FOLDER, to keep the data there")
    other.add_argument("folder", type=Path, help="a new or empty folder")
    commands.add_parser("backup", help="back up the data folder now")
    sort = commands.add_parser("organize", help="sort a folder of loose files into a new Shōgai data folder, with AI")
    sort.add_argument("folder", type=Path, help="the folder to sort; it is only read")
    sort.add_argument("out", type=Path, help="a new or empty folder, for `import` afterwards")
    sort.add_argument("--dry-run", action="store_true", help="show whom each file is about and stop")
    sort.add_argument("--yes", action="store_true", help="create the folders without asking")
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.command == "organize":
        return _organize(settings, args)
    try:
        if args.command == "import":
            print(import_data(args.folder, settings.data_dir, settings.backups).report())
        elif args.command == "copy":
            folder = args.folder.expanduser().resolve()
            print(f"Copied {copy_data(settings.data_dir, folder).describe()} to {folder}.\n"
                  f"The old folder {settings.data_dir} is unchanged: delete it once you have checked the new one.")
            if not settings.desktop:  # the app switches by itself
                print(f"To use the new one, set SHOGAI_DATA_DIR={folder} in backend/.env and restart Shōgai.")
        else:
            lock = hold_lock(settings.data_dir)
            try:
                if not contents(settings.data_dir).files:
                    print(f"{settings.data_dir} is empty: nothing to back up.")
                    return 0
                print(f"Backed up {settings.data_dir} in {backup(settings.data_dir, settings.backups, 'manual')}.")
            finally:
                os.close(lock)
    except (DataFolderError, OSError) as exc:
        print(f"{args.command.capitalize()} failed: {exc}", file=sys.stderr)
        return 1
    return 0


def _organize(settings: Settings, args: argparse.Namespace) -> int:
    from .gemini import friendly_error
    from .keychain import AppKeys
    from .model_choices import CHOICES_FILE, ModelChoices
    from .organize import organize

    # As the app: a switch to the local model on the Models page also keeps these notes on this computer.
    settings = settings.with_overrides(choices=ModelChoices(settings.data_dir / CHOICES_FILE),
                                       app_keys=AppKeys() if settings.desktop else None)
    try:
        return organize(settings, args.folder, args.out, dry_run=args.dry_run, yes=args.yes)
    except (DataFolderError, OSError, ValueError) as exc:
        print(f"Organize failed: {exc}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 — the model's errors: quota, bad key, malformed answer…
        print(f"Organize failed: {friendly_error(exc)}", file=sys.stderr)
    return 1
