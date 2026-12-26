"""The licences of everything in the Ubuntu app, into <app>/licenses. scripts/ubuntu-app.sh runs it with the app's
Python: python/ (CPython and the libraries linked into it), python-packages.txt, native/ (libde265, libheif, llama.cpp)
and rust/ (the crates in the app's own programs). Exits with an error if a text is missing or GPL code would ship."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path

TEXTS = ("LICENSE*", "LICENCE*", "COPYING*", "UNLICENSE*", "NOTICE*")
# Where Debian and Ubuntu keep the common licence texts, for crates that ship none.
COMMON = Path("/usr/share/common-licenses")
problems: list[str] = []


def texts_in(folder: Path) -> list[Path]:
    return sorted({f for pattern in TEXTS for f in folder.glob(pattern, case_sensitive=False) if f.is_file()})


def python(full: Path, app: Path, dest: Path) -> None:
    """CPython's licence and those of the libraries in the modules the app ships, with an index of which uses which."""
    dest.mkdir(parents=True)
    info = json.loads((full / "PYTHON.json").read_text())
    shutil.copy(full / info["license_path"], dest)
    rows, missing = [], set()
    for name, variants in sorted(info["build_info"]["extensions"].items()):
        chosen = next((v for v in variants if v.get("variant") == "default"), variants[0])
        lib = chosen.get("shared_lib")
        if not chosen.get("license_paths") or (lib and not (app / "python" / lib.removeprefix("install/")).exists()):
            continue  # needs no other licence, or left out of the app
        found = [full / rel for rel in chosen["license_paths"] if (full / rel).is_file()]
        missing.update(Path(rel).name for rel in chosen["license_paths"] if not (full / rel).is_file())
        for text in found:
            shutil.copy(text, dest)
        rows.append(f"{name}: {', '.join(t.name for t in found) or 'no text'} ({', '.join(chosen.get('licenses') or [])})")
    index = [f"CPython {info['python_version']} (python-build-standalone): {', '.join(info['licenses'])}, "
             f"{Path(info['license_path']).name}.", "", "Its modules built from other libraries, and their licences:", "", *rows]
    if missing:
        index += ["", "Named by the build but not in its archive: " + ", ".join(sorted(missing))]
    (dest / "README.txt").write_text("\n".join(index) + "\n")


def packages(app: Path, dest: Path) -> None:
    site = next((app / "python/lib").glob("python3.*/site-packages"))
    rows = []
    for dist in distributions(path=[str(site)]):
        meta = dist.metadata
        licence = meta.get("License-Expression") or meta.get("License") or ""
        if not licence or len(licence) > 80:  # some packages put the whole licence text here
            licence = "; ".join(c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::"))
        rows.append(f"{meta['Name']} {dist.version}: {licence or 'see its dist-info folder'}")
        if re.search(r"(^|[^L])GPL", licence):
            problems.append(f"{rows[-1]} (GPL)")
    dest.write_text("Python packages in Shōgai (their licence files are in python/lib/python3.*/site-packages/*.dist-info):\n\n"
                    + "\n".join(sorted(rows, key=str.lower)) + "\n")


def native(sources: list[str], src: Path, dest: Path) -> None:
    rows = []
    for source in sources:
        name, tag, commit, url = source.split()
        folder = dest / name
        folder.mkdir(parents=True)
        # llama.cpp also has the texts of the code it carries: licenses/, and files beside that code in vendor/.
        found = texts_in(src / name) + sorted((src / name / "licenses").glob("*"))
        vendored = [f for d in (src / name / "vendor").rglob("*") if d.is_dir() for f in texts_in(d)]
        for text in found:
            shutil.copy(text, folder)
        for text in vendored:
            shutil.copy(text, folder / ("-".join(text.relative_to(src / name / "vendor").parts)))
        if not found:
            problems.append(f"{name} has no licence text")
        rows.append(f"{name} {tag} (commit {commit}): {url}")
    vendor = src / "llama.cpp" / "vendor"
    # These carry their licence inside the source file.
    for file, start, end in (
        ("stb/stb_image.h", "This software is available under 2 licenses", None),
        ("miniaudio/miniaudio.h", "This software is available as a choice of the following licenses", None),
        ("sheredom/subprocess.h", None, "unlicense.org"),
    ):
        lines = (vendor / file).read_text(encoding="utf-8", errors="replace").splitlines()
        first = next((i for i, line in enumerate(lines) if start and line.startswith(start)), None if start else 0)
        last = next((i + 1 for i, line in enumerate(lines) if end and end in line), None if end else len(lines))
        if first is None or last is None:
            problems.append(f"no licence text found in llama.cpp's {file} (the file changed)")
            continue
        (dest / "llama.cpp" / f"LICENSE-{Path(file).stem}").write_text("\n".join(lines[first:last]) + "\n")
    (dest / "SOURCES.txt").write_text(
        "Native programs in Shōgai, built by scripts/ubuntu-app.sh from these sources:\n\n" + "\n".join(rows)
        + "\n\nlibde265 and libheif (LGPL-3.0) are unmodified and linked dynamically (app/lib); you may replace them with "
          "your own\nbuild of the same libraries. llama-server and both libraries hold LLVM's libc++ (Apache-2.0 with LLVM "
          "exceptions),\nfrom the Zig compiler that built them.\n")


def crates(folder: Path, dest: Path) -> None:
    """The crates linked into one Rust program: a list, and each one's licence files."""
    out = subprocess.run(["cargo", "metadata", "--quiet", "--format-version", "1", "--locked", "--filter-platform",
                          "x86_64-unknown-linux-gnu", "--manifest-path", str(folder / "Cargo.toml")],
                         check=True, capture_output=True, text=True).stdout
    meta = json.loads(out)
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    known = {p["id"]: p for p in meta["packages"]}
    root = meta["resolve"]["root"]
    seen, todo = set(), [root]
    while todo:  # normal dependencies only: what is linked into the program
        pid = todo.pop()
        if pid not in seen:
            seen.add(pid)
            todo += [d["pkg"] for d in nodes[pid]["deps"] if any(k["kind"] is None for k in d["dep_kinds"])]
    rows = []
    for package in sorted((known[pid] for pid in seen - {root}), key=lambda p: (p["name"], p["version"])):
        licence = package.get("license") or "see its licence file"
        rows.append(f"{package['name']} {package['version']}: {licence}")
        if "GPL" in licence and not re.search(r"\bOR\b", licence):
            problems.append(f"{rows[-1]} (copyleft, linked into {folder.name})")
        own = dest / f"{package['name']}-{package['version']}"
        own.mkdir(parents=True, exist_ok=True)
        texts = texts_in(Path(package["manifest_path"]).parent)
        for text in texts:
            shutil.copy(text, own)
        if not texts:
            if not re.search(r"MIT|Apache-2\.0|Zlib|MPL-2\.0", licence):
                problems.append(f"{rows[-1]}: no licence text, and no standard text fits")
            (own / "NOTICE").write_text(
                f"{package['name']} {package['version']}\nLicence: {licence}\n"
                f"Authors: {', '.join(package.get('authors') or []) or 'see the source'}\n"
                f"Source: {package.get('repository') or 'crates.io'}\n\n"
                "Its package has no licence file. The text of the Apache-2.0 and MPL-2.0 licences is in\n"
                f"{COMMON}; the MIT and Zlib licences are at https://spdx.org/licenses/.\n")
    (dest / f"{folder.name}.txt").write_text(f"Rust crates in {folder.name}:\n\n" + "\n".join(rows) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--python-full", type=Path, required=True)
    parser.add_argument("--native", type=Path, required=True, help="the folder with the native programs' sources")
    parser.add_argument("--source", action="append", default=[], help='"NAME TAG COMMIT URL"')
    parser.add_argument("--crate", action="append", default=[], type=Path)
    args = parser.parse_args()
    dest = args.app / "licenses"
    python(args.python_full, args.app, dest / "python")
    packages(args.app, dest / "python-packages.txt")
    native(args.source, args.native, dest / "native")
    for folder in args.crate:
        crates(folder, dest / "rust")
    if problems:
        sys.exit("\n".join(problems))


main()
