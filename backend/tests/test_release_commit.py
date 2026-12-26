"""One version number is one commit, on the Mac and on Ubuntu (scripts/release.sh). The real script runs in two checkouts
of a stand-in for GitHub (a bare repository), with the test suites and the app builds replaced by stand-ins; no network."""

import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts/release.sh"
PACKAGE = {"Darwin": "Shogai-{}-arm64.dmg", "Linux": "shogai_{}_amd64.deb"}
# Builds a "package" that says which commit it is from, and pushes $RACE meanwhile, as the other computer would.
BUILD = """#!/bin/sh
root="$(cd "$(dirname "$0")/.." && pwd)"; mkdir -p "$root/build/{folder}"; cd "$root/build/{folder}" || exit 1
file="{name}"; git -C "$root" rev-parse HEAD > "$file"; echo "0000 $file" > "$file.sha256"
[ -z "$RACE" ] || git -C "$root" push -q origin "$RACE"
"""
GH = '#!/bin/sh\n[ -n "$ASSETS" ] || exit 1\necho "$ASSETS"\n'


@pytest.fixture
def run(tmp_path):
    """run(command..., cwd=, **environment): with stand-ins for what the gate starts, and no one's git settings."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, text in {"uname": '#!/bin/sh\necho "$UNAME"\n', "gh": GH, "node": "#!/bin/sh\n", "uv": "#!/bin/sh\n",
                       "npm": '#!/bin/sh\n[ "$3" != ci ] || mkdir -p "$2/node_modules"\n', "cargo": "#!/bin/sh\n",
                       "pkg-config": "#!/bin/sh\n"}.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1",
           **{f"GIT_{who}_{what}": "test@example.com" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}

    def run(*command, cwd, ok=True, **more):
        done = subprocess.run(command, cwd=cwd, env=env | more, capture_output=True, text=True)
        assert (done.returncode == 0) == ok, done.stdout + done.stderr
        return done.stdout + done.stderr
    return run


@pytest.fixture
def computers(tmp_path, run):
    """GitHub's stand-in with version 1.0.0 on main, and its checkouts on a Mac and on Ubuntu."""
    github, mac, ubuntu = tmp_path / "github.git", tmp_path / "mac", tmp_path / "ubuntu"
    run("git", "init", "-q", "--bare", "-b", "main", str(github), cwd=tmp_path)
    run("git", "clone", "-q", str(github), str(mac), cwd=tmp_path)
    run("git", "checkout", "-q", "-b", "main", cwd=mac)
    for folder in ("scripts", "backend/shogai", "frontend", "heic2png", "desktop"):
        (mac / folder).mkdir(parents=True)
        (mac / folder / "kept").touch()
    (mac / "scripts/release.sh").write_text(SCRIPT.read_text())
    for script, folder, name in (("macos-app.sh", "macos", "Shogai-$(cat ../../VERSION)-arm64.dmg"),
                                 ("ubuntu-app.sh", "ubuntu", "shogai_$(cat ../../VERSION)_amd64.deb")):
        (mac / "scripts" / script).write_text(BUILD.replace("{folder}", folder).replace("{name}", name))
    for script in (mac / "scripts").glob("*.sh"):
        script.chmod(0o755)
    (mac / "backend/shogai/update_keys.txt").write_text("a-key\n")
    (mac / ".gitignore").write_text("build/\nnode_modules/\n")
    (mac / "VERSION").write_text("1.0.0\n")
    commit(run, mac)
    run("git", "clone", "-q", str(github), str(ubuntu), cwd=tmp_path)
    for checkout in (mac, ubuntu):
        (checkout / "frontend/node_modules").mkdir()
    return mac, ubuntu


def commit(run, checkout, push=True, **files) -> str:
    for name, text in files.items():
        (checkout / name).write_text(text)
    run("git", "add", "-A", cwd=checkout)
    run("git", "commit", "-q", "--allow-empty", "-m", "Work", cwd=checkout)
    if push:
        run("git", "push", "-q", "origin", "main", cwd=checkout)
    return run("git", "rev-parse", "HEAD", cwd=checkout).strip()


def built(checkout, system, version="1.0.0") -> str | None:
    """The commit of the package in build/release."""
    package = checkout / "build/release" / PACKAGE[system].format(version)
    assert package.exists() == package.with_name(package.name + ".sha256").exists()
    return package.read_text().strip() if package.exists() else None


def tagged(run, checkout, tag="v1.0.0") -> str:
    return run("git", "ls-remote", "origin", f"refs/tags/{tag}", cwd=checkout).partition("\t")[0]


@pytest.mark.parametrize("first, second", [("Darwin", "Linux"), ("Linux", "Darwin")])
def test_the_second_computer_builds_the_commit_of_the_first(run, computers, first, second):
    one, two = computers if first == "Darwin" else reversed(computers)
    saved = run("git", "rev-parse", "HEAD", cwd=one).strip()
    assert "Saved on GitHub" in run("scripts/release.sh", cwd=one, UNAME=first)
    assert built(one, first) == tagged(run, one) == saved

    run("git", "pull", "-q", cwd=two)
    later = commit(run, two, later="main went on")
    (two / "notes.txt").write_text("not committed")  # where the build does not read
    said = run("scripts/release.sh", cwd=two, UNAME=second)
    assert f"at commit {saved[:7]}" in said and "stays as it is" in said
    assert built(two, second) == tagged(run, two) == saved
    # The checkout is untouched, on its branch.
    assert run("git", "rev-parse", "HEAD", "--abbrev-ref", "HEAD", cwd=two).split() == [later, "main"]
    assert run("git", "status", "--porcelain", cwd=two).split() == ["??", "notes.txt"]
    run("scripts/release.sh", cwd=two, UNAME=second)  # and again, in the source folder that is there now
    assert built(two, second) == saved


def test_the_apps_can_be_at_different_versions(run, computers):
    mac, ubuntu = computers
    run("scripts/release.sh", cwd=mac, UNAME="Darwin")
    newer = commit(run, ubuntu, VERSION="1.0.1\n")
    run("scripts/release.sh", cwd=ubuntu, UNAME="Linux")
    assert (built(ubuntu, "Linux", "1.0.1"), built(ubuntu, "Linux")) == (newer, None)
    assert tagged(run, mac, "v1.0.1") == newer != tagged(run, mac)


def test_both_at_once_from_different_commits(run, computers):
    mac, ubuntu = computers
    other = commit(run, mac, later="main went on")
    run("git", "fetch", "-q", cwd=ubuntu)
    said = run("scripts/release.sh", cwd=ubuntu, UNAME="Linux", RACE=f"{other}:refs/tags/v1.0.0", ok=False)
    assert "has built 1.0.0 meanwhile" in said
    assert built(ubuntu, "Linux") is None and tagged(run, mac) == other


def test_what_is_not_on_main_is_only_tried(run, computers):
    mac, _ = computers
    commit(run, mac, push=False)
    assert "not on GitHub's main" in run("scripts/release.sh", cwd=mac, UNAME="Darwin", ok=False)
    (mac / "VERSION").write_text("1.0.0 \n")
    assert "Uncommitted changes" in run("scripts/release.sh", cwd=mac, UNAME="Darwin", ok=False)
    assert "as a try" in run("scripts/release.sh", "--allow-dirty", cwd=mac, UNAME="Darwin")
    assert built(mac, "Darwin") is None and tagged(run, mac) == ""


def test_github_out_of_reach(run, computers):
    mac, _ = computers
    run("git", "remote", "set-url", "origin", str(mac / "nowhere"), cwd=mac)
    assert "can't be reached" in run("scripts/release.sh", cwd=mac, UNAME="Darwin", ok=False)
    assert built(mac, "Darwin") is None


@pytest.mark.parametrize("system, assets, said", [
    ("Linux", "Shogai-1.0.0-arm64.dmg\nupdate.json", None),  # the Mac's release, waiting for the package
    ("Linux", "Shogai-1.0.0-arm64.dmg\nshogai_1.0.0_amd64.deb", "published already"),
    ("Darwin", "Shogai-1.0.0-arm64.dmg", "published already"),
    ("Darwin", "shogai_1.0.0_amd64.deb", "can skip a version"),
])
def test_a_published_version_is_not_built_again(run, computers, system, assets, said):
    mac, ubuntu = computers
    run("git", "push", "-q", "origin", "HEAD:refs/tags/v1.0.0", cwd=mac)
    checkout = mac if system == "Darwin" else ubuntu
    output = run("scripts/release.sh", cwd=checkout, UNAME=system, ASSETS=assets, ok=said is None)
    assert said is None or re.search(said, output)
    assert (built(checkout, system) is None) == (said is not None)
