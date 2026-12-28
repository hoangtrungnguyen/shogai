"""Importing a data folder into the app's, and backups (shogai.datafolder, TSK-009.4)."""

import os
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from shogai import datafolder
from shogai.datafolder import DataFolderError, backup, copy_data, hold_lock, import_data

BACKEND = Path(__file__).resolve().parent.parent


def make_data(root: Path, people: dict[str, str], extra: bool = True) -> Path:
    for slug, text in people.items():
        (root / "people" / slug / "sources").mkdir(parents=True)
        (root / "people" / slug / "profile.md").write_text(text, encoding="utf-8")
        (root / "people" / slug / "sources" / "note.md").write_text(f"note about {slug}", encoding="utf-8")
    if extra:
        (root / "settings").mkdir()
        (root / "settings" / "models.json").write_text('{"text": "local"}')
        (root / "people" / next(iter(people)) / "media").mkdir()
        (root / "people" / next(iter(people)) / "media" / "photo.jpg").write_bytes(os.urandom(300_000))
        (root / ".cache" / "previews").mkdir(parents=True)
        (root / ".cache" / "previews" / "p.jpg").write_bytes(b"rebuildable")
    return root


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink() and p.name != datafolder.LOCK}


def test_import_backs_up_then_replaces_with_an_identical_copy(tmp_path):
    source = make_data(tmp_path / "repo" / "data", {"an": "# An\n", "bao": "# Bảo Yến\n", "chi": "# Chi\n"})
    (source / "people" / "an" / "latest.md").symlink_to("profile.md")
    data = make_data(tmp_path / "app" / "data", {"old-friend": "# Old friend\n"}, extra=False)
    before = tree(data)

    done = import_data(source, data, tmp_path / "app" / "backups")

    after = tree(data)
    expected = {k: v for k, v in tree(source).items() if not k.startswith(".cache")}
    assert after == expected  # every file, byte for byte; the preview cache is rebuilt, not copied
    assert os.readlink(data / "people" / "an" / "latest.md") == "profile.md"
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert (done.contents.people, done.replaced.people) == (3, 1)

    # The data it replaced is in the archive, readable only by you, in scripts/docker.sh's naming.
    assert done.backup.parent == tmp_path / "app" / "backups"
    assert done.backup.name.endswith("-before-import.tar.gz")
    assert stat.S_IMODE(done.backup.stat().st_mode) == 0o600
    restored = tmp_path / "restored"
    with tarfile.open(done.backup) as tar:
        tar.extractall(restored, filter="data")
    assert tree(restored) == before
    assert "3 people" in done.report() and str(done.backup) in done.report()
    # No staging or replaced folder is left beside the data.
    assert sorted(p.name for p in (tmp_path / "app").iterdir()) == ["backups", "data"]


def test_a_source_checkout_means_its_data_folder(tmp_path):
    make_data(tmp_path / "repo" / "data", {"an": "# An\n"})
    done = import_data(tmp_path / "repo", tmp_path / "app" / "data", tmp_path / "app" / "backups")
    assert done.source == (tmp_path / "repo" / "data").resolve()
    assert done.backup is None  # the app's folder was empty: nothing to back up
    assert (tmp_path / "app" / "data" / "people" / "an" / "profile.md").read_text() == "# An\n"


@pytest.mark.parametrize("pick", ["no-people", "missing", "own", "inside"])
def test_refusals_change_nothing(tmp_path, pick):
    data = make_data(tmp_path / "app" / "data", {"an": "# An\n"})
    (tmp_path / "no-people" / "notes").mkdir(parents=True)
    folder = {"no-people": tmp_path / "no-people", "missing": tmp_path / "nope", "own": data,
              "inside": data / "people"}[pick]
    before = tree(data)
    with pytest.raises(DataFolderError):
        import_data(folder, data, tmp_path / "app" / "backups")
    assert tree(data) == before
    assert not (tmp_path / "app" / "backups").exists()


def test_a_copy_that_does_not_match_changes_nothing(tmp_path, monkeypatch):
    source = make_data(tmp_path / "src", {"an": "# An\n"})
    data = make_data(tmp_path / "app" / "data", {"old": "# Old\n"}, extra=False)
    before = tree(data)

    def corrupt(src, copy):
        (copy / "people" / "an" / "profile.md").write_text("# Damaged\n")
        real_verify(src, copy)

    real_verify = datafolder._verify_copy
    monkeypatch.setattr(datafolder, "_verify_copy", corrupt)
    with pytest.raises(DataFolderError, match="differs"):
        import_data(source, data, tmp_path / "app" / "backups")
    assert tree(data) == before
    assert sorted(p.name for p in (tmp_path / "app").iterdir()) == ["backups", "data"]  # the staging copy is gone


def test_no_import_while_a_server_uses_the_folder(tmp_path):
    source = make_data(tmp_path / "src", {"an": "# An\n"})
    data = make_data(tmp_path / "app" / "data", {"old": "# Old\n"}, extra=False)
    fd = hold_lock(data)
    try:
        with pytest.raises(DataFolderError, match="Another Shōgai"):
            import_data(source, data, tmp_path / "app" / "backups")
    finally:
        os.close(fd)
    assert (data / "people" / "old").is_dir()
    import_data(source, data, tmp_path / "app" / "backups")  # free again


def test_not_enough_space_is_said_before_anything_changes(tmp_path, monkeypatch):
    source = make_data(tmp_path / "src", {"an": "# An\n"})
    data = make_data(tmp_path / "app" / "data", {"old": "# Old\n"}, extra=False)
    monkeypatch.setattr(datafolder.shutil, "disk_usage", lambda _: SimpleNamespace(free=10 * 1024 * 1024))
    with pytest.raises(DataFolderError, match="Not enough free disk space"):
        import_data(source, data, tmp_path / "app" / "backups")
    assert (data / "people" / "old").is_dir() and not (tmp_path / "app" / "backups").exists()


@pytest.mark.parametrize("new", ["missing", "empty"])
def test_a_copy_is_identical_and_leaves_the_original(tmp_path, new):
    data = make_data(tmp_path / "app" / "data", {"an": "# An\n", "bao": "# Bảo Yến\n"})
    (data / "people" / "an" / "latest.md").symlink_to("profile.md")
    before = tree(data)
    folder = tmp_path / "Đĩa ngoài" / "Shogai"
    if new == "empty":  # made in Finder, with what a copy stopped half-way left behind
        (folder / datafolder.COPYING / "people" / "an").mkdir(parents=True)
        (folder / ".DS_Store").write_bytes(b"finder")

    copied = copy_data(data, folder)

    assert copied.people == 2
    after = {k: v for k, v in tree(folder).items() if k != ".DS_Store"}
    assert after == {k: v for k, v in before.items() if not k.startswith(".cache")}
    assert os.readlink(folder / "people" / "an" / "latest.md") == "profile.md"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert not (folder / datafolder.COPYING).exists()
    assert tree(data) == before


def test_copying_nobody_still_makes_a_data_folder(tmp_path):
    (tmp_path / "data").mkdir()
    copy_data(tmp_path / "data", tmp_path / "new")
    assert (tmp_path / "new" / "people").is_dir()


@pytest.mark.parametrize("pick", ["not-empty", "own", "inside", "a-file", "data-missing"])
def test_copy_refusals_change_nothing(tmp_path, pick):
    data = make_data(tmp_path / "app" / "data", {"an": "# An\n"})
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "notes.txt").write_text("mine")
    folder = {"not-empty": tmp_path / "used", "own": data, "inside": data / "copy", "a-file": tmp_path / "used" / "notes.txt",
              "data-missing": tmp_path / "new"}[pick]
    before = tree(tmp_path)
    with pytest.raises(DataFolderError):
        copy_data(tmp_path / "unplugged" if pick == "data-missing" else data, folder)
    assert tree(tmp_path) == before
    assert not (data / "copy").exists() and not (tmp_path / "new").exists() and not (tmp_path / "unplugged").exists()


@pytest.mark.parametrize("fails", ["verify", "rename"])
def test_a_failed_copy_leaves_no_personal_data_behind(tmp_path, monkeypatch, fails):
    data = make_data(tmp_path / "data", {"an": "# An\n"})
    before = tree(data)
    if fails == "verify":
        real_verify = datafolder._verify_copy

        def corrupt(src, copy):
            (copy / "people" / "an" / "profile.md").write_text("# Damaged\n")
            real_verify(src, copy)

        monkeypatch.setattr(datafolder, "_verify_copy", corrupt)
    else:
        real_rename = Path.rename

        def rename(self, target):
            if self.name == "people":
                raise OSError("disk unplugged")
            return real_rename(self, target)

        monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises((DataFolderError, OSError)):
        copy_data(data, tmp_path / "new")
    assert list((tmp_path / "new").iterdir()) == []
    assert tree(data) == before


def test_copy_errors_name_no_one(tmp_path):
    data = make_data(tmp_path / "data", {"quillon-brevaszky": "# Quillon\n"})
    os.mkfifo(data / "people" / "quillon-brevaszky" / "media" / "pipe")  # a file that cannot be copied
    with pytest.raises(DataFolderError, match="1 file could not be copied") as error:
        copy_data(data, tmp_path / "new")
    assert "quillon" not in str(error.value)
    assert list((tmp_path / "new").iterdir()) == []


def test_no_copy_while_a_server_uses_the_folder(tmp_path):
    data = make_data(tmp_path / "data", {"an": "# An\n"})
    fd = hold_lock(data)
    try:
        with pytest.raises(DataFolderError, match="Another Shōgai"):
            copy_data(data, tmp_path / "new")
    finally:
        os.close(fd)
    assert not (tmp_path / "new").exists()


def test_backup_reads_back_and_leaves_out_caches(tmp_path):
    data = make_data(tmp_path / "data", {"an": "# An\n", "bao": "# Bao\n"})
    archive = backup(data, tmp_path / "backups", "manual")
    with tarfile.open(archive) as tar:
        names = {m.name for m in tar.getmembers()}
    assert "./people/an/profile.md" in names and "./settings/models.json" in names
    assert not any(n.startswith("./.cache") for n in names)
    assert stat.S_IMODE((tmp_path / "backups").stat().st_mode) == 0o700


def run_shogai(*args: str, **env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("SHOGAI_", "GEMINI", "GOOGLE_API"))}
    return subprocess.run([sys.executable, "-m", "shogai", *args], cwd=BACKEND, env={**clean, **env},
                          capture_output=True, text=True, timeout=60)


def test_command_line(tmp_path):
    source = make_data(tmp_path / "src", {"an": "# An\n"})
    data = make_data(tmp_path / "app" / "data", {"old": "# Old\n"}, extra=False)
    env = {"SHOGAI_DATA_DIR": str(data), "SHOGAI_BACKUP_PATH": str(tmp_path / "app" / "backups")}

    done = run_shogai("import", str(source), **env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("Imported 1 person") and "before-import.tar.gz" in done.stdout

    done = run_shogai("backup", **env)
    assert done.returncode == 0 and "-manual.tar.gz" in done.stdout

    done = run_shogai("copy", str(tmp_path / "moved"), **env)
    assert done.returncode == 0 and done.stdout.startswith("Copied 1 person"), done.stderr
    assert f"SHOGAI_DATA_DIR={tmp_path / 'moved'}" in done.stdout  # from source you switch it yourself
    assert (tmp_path / "moved" / "people" / "an").is_dir() and (data / "people" / "an").is_dir()
    done = run_shogai("copy", str(tmp_path / "moved"), **env, SHOGAI_DESKTOP="1")
    assert done.returncode == 1 and done.stderr.startswith("Copy failed:") and "is not empty" in done.stderr

    done = run_shogai("import", str(tmp_path / "nowhere"), **env)
    assert done.returncode == 1 and done.stderr.startswith("Import failed:") and "is not a folder" in done.stderr
    assert (data / "people" / "an").is_dir()


def test_the_apps_server_will_not_share_its_data_folder(tmp_path):
    data = tmp_path / "data"
    fd = hold_lock(data)
    try:
        done = run_shogai(SHOGAI_DESKTOP="1", SHOGAI_DATA_DIR=str(data), SHOGAI_PORT="9", SHOGAI_PUBLIC_PORT="0")
    finally:
        os.close(fd)
    assert done.returncode == 1 and "Another Shōgai is using" in done.stderr
