#!/usr/bin/env bash
# Build Shogai.app for macOS (TSK-009). The bundle holds its own Python with the backend's locked dependencies
# (TSK-009.1), heic2png with libheif and llama-server built from pinned sources (TSK-009.2), and its executable, a
# Tauri window (desktop/, TSK-009.3) that starts the backend and shows its UI. Native parts are built by
# scripts/macos-native.sh. It runs on a Mac with no Homebrew, Python, uv, Node or Rust. Every binary is signed.
# The DMG holds it (TSK-009.6); scripts/release.sh runs every test, then makes and checks the DMG. Not yet: Developer
# ID signing and notarization, which need the Apple Developer account.
#
#   ./scripts/macos-app.sh            build build/macos/Shogai.app
#   ./scripts/macos-app.sh check      build, then run a copy of the app with an empty environment and check it: its
#                                     server answers on 127.0.0.1 only and its window loads the UI, it starts the
#                                     local model when a job uses it (if downloaded) and stops both on quit, its
#                                     server stops if the app is killed, its data folder is in Application Support
#                                     and an import backs it up and copies another one in exactly (TSK-009.4), its
#                                     setup screen downloads the local model, resuming after a cut connection, from
#                                     a stand-in for Hugging Face (scripts/model-mirror.py; TSK-009.5), the bundled
#                                     HEIC decoders work, an offline session makes no outbound connection and
#                                     leaves no personal data in logs or caches (scripts/privacy-check.sh; TSK-009.8),
#                                     and it updates itself to a newer version, from a stand-in for GitHub
#   ./scripts/macos-app.sh dmg        build, then make build/macos/Shogai-<version>-arm64.dmg (the app and a link to
#                                     Applications, with its SHA256 beside it) and run the check on the app copied
#                                     out of it, as dragging it to Applications does
#
# Layout: Contents/Resources/python is a relocatable CPython (python-build-standalone) with the
# dependencies of backend/uv.lock in its site-packages; Contents/Resources/app mirrors the repository (backend/shogai,
# frontend/dist, scripts/local-llm.sh, VERSION), so the backend finds its files the way it does from source, plus
# bin/ (heic2png, llama-server) and lib/ (libheif, libde265), which the backend and local-llm.sh use first. A .pth
# file puts app/backend on the import path, so `python3 -I -B -m shogai` runs it from anywhere. Licences of everything
# shipped: Contents/Resources/licenses.
#
# Python is one pinned python-build-standalone build (below), checked against its SHA256, whichever uv is installed;
# its full archive, also pinned, gives the licence texts of the libraries linked into it (OpenSSL, SQLite, ...).
# Both are downloaded once into build/python.
#
# Needs (build machine only): uv, npm, zstd (brew install zstd: reads Python's full archive), and what
# scripts/macos-native.sh needs (git, cargo, Xcode command line tools). Apple Silicon (arm64), macOS 14 or later.
#
# Environment (all optional):
#   SHOGAI_APP_OUT        output folder (default build/macos)
#   SHOGAI_CHECK_ALL      1: a check this Mac cannot run (no downloaded model to use, too little free disk) fails
#                         the run instead of being skipped with a note; scripts/release.sh sets it
#   SHOGAI_LOCAL_LLM_FALLBACK  put into the app: the address of a computer that shares the local model
#                         (scripts/share-model.sh), for when the app can't download it from Hugging Face
#   SHOGAI_SIGN_IDENTITY  codesign identity (default "-": ad hoc, for this Mac). A Developer ID identity also turns
#                         on the hardened runtime and a secure timestamp, as notarization requires (TSK-009.6)
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-build}"
case "$MODE" in
  build | check | dmg) ;;
  -h | --help) sed -n '2,45p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: build, check, dmg)" ;;
esac

[ "$(uname -s)" = Darwin ] || die "Builds the macOS app: run it on a Mac."
[ "$(uname -m)" = arm64 ] || die "Apple Silicon only for now (this Mac is $(uname -m))."
command -v uv > /dev/null || die "uv is needed to build the app: https://docs.astral.sh/uv/"
command -v npm > /dev/null || die "npm is needed to build the UI."

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# CPython 3.13 (as in the Dockerfile): python-build-standalone release, version, and the SHA256 of its archives
# (from the release's SHA256SUMS): the stripped install the app runs, and the full build for its licence texts.
PY_RELEASE=20260510
PY_VERSION=3.13.13
PY_INSTALL=(install_only_stripped.tar.gz 16d2332d950178968534e65fe09f01f876d13af1147176fd0c77a74c9e4d1a4b)
PY_FULL=(pgo+lto-full.tar.zst ed9ff7ac1df91017169e9d76695d060064e4529f2c11758a9f826fb5e49a105b)
PY_CACHE="$ROOT/build/python"
OUT="${SHOGAI_APP_OUT:-$ROOT/build/macos}"
APP="$OUT/Shogai.app"
RES="$APP/Contents/Resources"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
IDENTITY="${SHOGAI_SIGN_IDENTITY:--}"
DMG="$OUT/Shogai-$VERSION-arm64.dmg"
NATIVE_OUT="$ROOT/build/native/out"

# fetch_python VARIANT SHA256: prints the path of that python-build-standalone archive in build/python, downloaded
# once (resumed if cut) and checked against its SHA256 each time; a wrong file is deleted.
fetch_python() {
  local name="cpython-$PY_VERSION+$PY_RELEASE-aarch64-apple-darwin-$1" path
  path="$PY_CACHE/$name"
  if [ ! -f "$path" ]; then
    mkdir -p "$PY_CACHE"
    echo "Downloading $name ..." >&2
    curl -fL --silent --show-error --retry 3 -C - -o "$path.part" \
      "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_RELEASE/${name//+/%2B}" >&2 \
      || die "Downloading $name failed; run again to resume."
    mv "$path.part" "$path"
  fi
  if [ "$(shasum -a 256 "$path" | cut -d' ' -f1)" != "$2" ]; then
    rm -f "$path"
    die "$name has the wrong SHA256 and was deleted; run again."
  fi
  echo "$path"
}

# python_licences PYTHON DEST: CPython's licence and those of the libraries linked into the modules the app ships
# (from the full build's licenses/ and PYTHON.json), with an index of which module uses which. A text the index
# names but the archive lacks is listed as missing, not made up.
python_licences() {
  local py="$1" dest="$2" full work="$OUT/python-full"
  full="$(fetch_python "${PY_FULL[@]}")"
  command -v zstd > /dev/null || die "zstd is needed to read Python's licences: brew install zstd"
  rm -rf "$work" "$dest"
  mkdir -p "$work" "$dest"
  zstd -dcq "$full" | tar -xf - -C "$work" python/licenses python/PYTHON.json
  "$py" -I -B - "$work/python" "$RES" "$dest" "$PY_VERSION+$PY_RELEASE" <<'PYLIC'
import json, shutil, sys
from pathlib import Path

full, res, dest, version = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
info = json.loads((full / "PYTHON.json").read_text())
shutil.copy(full / info["license_path"], dest)
rows, missing = [], set()
for name, variants in sorted(info["build_info"]["extensions"].items()):
    v = next((x for x in variants if x.get("variant") == "default"), variants[0])
    lib = v.get("shared_lib")
    if not v.get("license_paths") or (lib and not (res / "python" / lib.removeprefix("install/")).exists()):
        continue  # needs no other licence, or left out of the app
    texts = []
    for rel in v["license_paths"]:
        if (full / rel).is_file():
            shutil.copy(full / rel, dest)
            texts.append(Path(rel).name)
        else:
            missing.add(Path(rel).name)
    ids = ", ".join(v.get("licenses") or [])
    rows.append(f"{name}: {', '.join(texts) or 'no text'}" + (f" ({ids})" if ids else ""))
index = [f"CPython {version} (python-build-standalone): {', '.join(info['licenses'])}, "
         f"{Path(info['license_path']).name}.", "", "Its modules built from other libraries, and their licences:", ""]
index += rows
if missing:
    index += ["", "Named by the build but not in its archive: " + ", ".join(sorted(missing))]
(dest / "README.txt").write_text("\n".join(index) + "\n")
PYLIC
  rm -rf "$work"
}

build() {
  echo "Building $APP (Shōgai $VERSION, Python $PY_VERSION, arm64)"
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS" "$RES/app/backend" "$RES/app/frontend" "$RES/app/scripts"

  # --- Python: the pinned relocatable CPython; never the system's, Homebrew's or whichever uv has.
  local src
  src="$(fetch_python "${PY_INSTALL[@]}")"
  tar -xzf "$src" -C "$RES"  # its one folder is python/
  local py="$RES/python/bin/python3"
  local minor
  [ "$("$py" -I -c 'import platform; print(platform.python_version())')" = "$PY_VERSION" ] \
    || die "The Python archive is not $PY_VERSION."
  minor="$("$py" -I -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
  local stdlib="$RES/python/lib/python$minor"
  # Not used by the app: the test suite, Tk, IDLE, pip's bootstrap.
  rm -rf "$stdlib/test" "$stdlib/idlelib" "$stdlib/tkinter" "$stdlib/turtledemo" "$stdlib/ensurepip" \
    "$stdlib/lib-dynload"/_tkinter.* "$RES/python/lib"/libtcl* "$RES/python/lib"/libtk* "$RES/python/lib/pkgconfig" \
    "$RES/python/lib/tcl"* "$RES/python/lib/tk"* "$RES/python/lib/itcl"* "$RES/python/lib/thread"* \
    "$RES/python/share" "$RES/python/include"
  find "$RES/python" -name __pycache__ -type d -prune -exec rm -rf {} +
  # This build's python3 has the interpreter linked in, and nothing else in the app loads libpython (17 MB): leave it
  # out. A build whose python3 links it keeps it, with a relative install name instead of python-build-standalone's
  # /install prefix (then re-signed ad hoc: arm64 runs no unsigned code).
  if otool -L "$RES/python/bin/python$minor" | grep -q "libpython$minor"; then
    install_name_tool -id "@rpath/libpython$minor.dylib" "$RES/python/lib/libpython$minor.dylib" 2> /dev/null
    codesign --force --sign - "$RES/python/lib/libpython$minor.dylib" 2> /dev/null
  else
    rm -f "$RES/python/lib/libpython$minor.dylib"
  fi

  # --- Dependencies: exactly backend/uv.lock, wheels only.
  local req="$OUT/requirements.txt"
  uv export --quiet --project "$ROOT/backend" --frozen --no-dev --no-emit-project --no-hashes -o "$req"
  uv pip install --quiet --python "$py" --break-system-packages --only-binary :all: -r "$req"
  rm -f "$stdlib/EXTERNALLY-MANAGED"
  # The app installs nothing and starts no console scripts (their #! lines name this build folder).
  rm -rf "$stdlib/site-packages/pip" "$stdlib/site-packages"/pip-*.dist-info
  find "$RES/python/bin" -mindepth 1 ! -name 'python*' -exec rm -f {} +
  rm -f "$RES/python/bin"/python*-config

  # --- The app: the repository's layout, so PROJECT_DIR-relative paths in config.py work unchanged.
  rsync -a --exclude __pycache__ --exclude '*.pyc' "$ROOT/backend/shogai" "$RES/app/backend/"
  cp "$ROOT/VERSION" "$RES/app/VERSION"
  cp "$ROOT/scripts/local-llm.sh" "$RES/app/scripts/"
  npm --prefix "$ROOT/frontend" run build > /dev/null
  rsync -a "$ROOT/frontend/dist" "$RES/app/frontend/"
  # site-packages/../../../../ is Resources/: put Resources/app/backend on sys.path.
  echo "../../../../app/backend" > "$stdlib/site-packages/shogai-app.pth"

  # --- Native programs (TSK-009.2): built once from pinned sources, then reused.
  "$ROOT/scripts/macos-native.sh"
  cp -R "$NATIVE_OUT/bin" "$NATIVE_OUT/lib" "$RES/app/"

  # --- Licences: the native programs' texts, Python's and its libraries', and each Python package's (its dist-info
  # keeps its own files).
  mkdir -p "$RES/licenses"
  cp -R "$NATIVE_OUT/licenses/" "$RES/licenses/native"
  python_licences "$py" "$RES/licenses/python"
  "$py" -I -B - "$stdlib/site-packages" > "$RES/licenses/python-packages.txt" <<'PYLIC'
import sys
from importlib.metadata import distributions

rows = []
for dist in distributions(path=[sys.argv[1]]):
    meta = dist.metadata
    licence = meta.get("License-Expression") or meta.get("License") or ""
    if not licence or len(licence) > 80:  # some packages put the whole licence text here
        licence = "; ".join(c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::"))
    rows.append(f"{meta['Name']} {dist.version}: {licence or 'see its dist-info folder'}")
print("Python packages in Shōgai (their licence files are in python/lib/python3.*/site-packages/*.dist-info):\n")
print("\n".join(sorted(rows, key=str.lower)))
PYLIC
  # No GPL code may ship: pillow-heif's x265 encoder is why the app reads HEIC with pi-heif.
  local gpl
  gpl="$(grep -E '(^|[^L])GPL' "$RES/licenses/python-packages.txt" || true)"
  [ -z "$gpl" ] || die "GPL-licensed Python packages would ship in the app:"$'\n'"$gpl"
  [ -z "$(find "$APP" -iname '*x265*' -print -quit)" ] || die "An x265 (GPL) library is in the app."

  # --- Bytecode, compiled now: the signed bundle must never be written to at run time (hence -B at start).
  # unchecked-hash: valid whatever the file times become after copying, zipping or a DMG.
  # -s/-p: the paths recorded in the bytecode start at the bundle, not at this Mac's build folder. Bytecode the
  # build itself left (uv and the steps above ran this Python) goes first: it records them.
  find "$RES" -name __pycache__ -type d -prune -exec rm -rf {} +
  "$py" -I -B -m compileall -f -q -j 0 --invalidation-mode unchecked-hash -s "$RES" -p Shogai.app/Contents/Resources \
    "$RES/python/lib" "$RES/app/backend" > /dev/null

  # --- The build, as the sidebar shows it (scripts/docker.sh does the same with environment variables).
  local commit
  commit="$(git -C "$ROOT" rev-parse --short HEAD 2> /dev/null || echo unknown)"
  # "-dirty": a tracked file changed, or an untracked one sits where the build reads (scripts/release.sh and
  # scripts/publish-release.sh go by the same rule). Other untracked files, such as notes, change nothing built.
  if [ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no 2> /dev/null)" ] || [ -n "$(git -C "$ROOT" \
    ls-files --others --exclude-standard -- backend frontend desktop heic2png scripts VERSION 2> /dev/null)" ]; then
    commit="$commit-dirty"
  fi
  printf 'SHOGAI_COMMIT=%s\nSHOGAI_BUILD_DATE=%s\n' "$commit" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    > "$RES/app/build-info.env"
  # A computer that shares the local model (scripts/share-model.sh), for when Hugging Face can't be reached.
  [ -z "${SHOGAI_LOCAL_LLM_FALLBACK:-}" ] || echo "SHOGAI_LOCAL_LLM_FALLBACK=$SHOGAI_LOCAL_LLM_FALLBACK" >> "$RES/app/build-info.env"

  # --- The executable (desktop/): starts the backend above and shows its UI in a window. And the icon.
  cp "$NATIVE_OUT/macos/Shogai" "$APP/Contents/MacOS/Shogai"
  local iconset="$OUT/Shogai.iconset" size
  rm -rf "$iconset" && mkdir -p "$iconset"
  for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$ROOT/desktop/icons/icon.png" --out "$iconset/icon_${size}x${size}.png" > /dev/null
    sips -z $((size * 2)) $((size * 2)) "$ROOT/desktop/icons/icon.png" --out "$iconset/icon_${size}x${size}@2x.png" \
      > /dev/null
  done
  iconutil -c icns "$iconset" -o "$RES/Shogai.icns"
  rm -rf "$iconset"
  cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Shōgai</string>
  <key>CFBundleDisplayName</key><string>Shōgai</string>
  <key>CFBundleIdentifier</key><string>app.shogai.Shogai</string>
  <key>CFBundleExecutable</key><string>Shogai</string>
  <key>CFBundleIconFile</key><string>Shogai</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Shōgai records voice notes about the people in your circle when you press record. They stay on this Mac.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
PLIST

  sign

  # --- Nothing in it may point at the build machine.
  local bad
  bad="$(find "$APP" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 \
    | xargs -0 otool -L 2> /dev/null | grep -E '^\s+(/opt/homebrew|/usr/local|/Users/|/Library/Frameworks/Python)' || true)"
  [ -z "$bad" ] || die "The bundle links to files outside it and the system:"$'\n'"$bad"
  # ...nor name it: a path with the builder's user name would ship to every user.
  bad="$(grep -rlF -e "$HOME" -e "$ROOT" "$APP" || true)"
  [ -z "$bad" ] || die "Files in the bundle name this Mac's folders:"$'\n'"$bad"

  echo "Built $APP ($(du -sh "$APP" | cut -f1), signed $([ "$IDENTITY" = - ] && echo "ad hoc" || echo "as $IDENTITY"))"
}

# Sign every Mach-O file (Python, its extension modules, libheif, heic2png, llama-server), then the app with its
# executable, which seals all other files. Ad hoc by default: enough to run on this Mac (Apple Silicon runs no
# unsigned code). The hardened runtime only comes with a real identity: with ad hoc signatures it refused to load
# libpython ("different Team IDs"), as it would Python's extension modules. It also needs the microphone entitlement
# for the voice recorder.
sign() {
  local flags=(--force --sign "$IDENTITY") app_flags=()
  [ "$IDENTITY" = - ] || flags+=(--options runtime --timestamp)
  [ "$IDENTITY" = - ] || app_flags=(--entitlements "$ROOT/desktop/entitlements.plist")
  local file count=0
  while IFS= read -r -d '' file; do
    if file -b "$file" | grep -q '^Mach-O'; then
      codesign "${flags[@]}" "$file" 2> /dev/null || die "codesign failed on $file"
      count=$((count + 1))
    fi
  done < <(find "$RES" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0)
  codesign "${flags[@]}" ${app_flags[@]+"${app_flags[@]}"} "$APP" 2> /dev/null || die "codesign failed on $APP"
  codesign --verify --strict --deep "$APP" || die "The app's signature does not verify."
  echo "Signed $count binaries and the app."
}

# Run a copy of the app with an empty environment (no Homebrew, uv or user Python on PATH, a fresh HOME and data
# folder), its window hidden, and check it serves the API and UI from the bundle alone, on 127.0.0.1 only, starts
# and stops the local model with it, and leaves nothing running when it quits or is killed.
tmp="" app_pid=""
# not_checked WHAT: a check this Mac cannot run: a note, or with SHOGAI_CHECK_ALL=1 the end of the run.
not_checked() {
  [ "${SHOGAI_CHECK_ALL:-}" != 1 ] || die "Not checked, and SHOGAI_CHECK_ALL=1 needs every check: $*"
  echo "Not checked: $*"
}

free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
app_log() { cat "$tmp/home/Library/Logs/Shogai/shogai.log" 2> /dev/null || true; }
listening() { lsof -nP -t -iTCP:"$1" -sTCP:LISTEN 2> /dev/null | head -1; }
gone() { ! kill -0 "$1" 2> /dev/null; }
answers() { curl -fsS "$1" -o /dev/null 2> /dev/null; }
# wait_until SECONDS WHAT COMMAND...: poll COMMAND every 0.2 s.
wait_until() {
  local limit="$1" what="$2" start=$SECONDS
  shift 2
  until "$@"; do
    [ $((SECONDS - start)) -lt "$limit" ] || { app_log | tail -30 >&2; die "Timed out after $limit s: $what"; }
    sleep 0.2
  done
}

# launch_app [VAR=value ...]: start the copied app on a free port (sets app_pid, port, base).
# Its setup screen downloads the local model if it is missing: from a mirror where nothing listens, unless VARs
# name another (check_download), so the check never fetches 738 MB from Hugging Face. Nor does it look for updates on
# GitHub (check_update has a stand-in, and sets `installed` to another copy of the app than $tmp/Shogai.app).
installed=""
launch_app() {
  port="$(free_port)"
  base="http://127.0.0.1:$port"
  (cd "$tmp/home" && exec env -i HOME="$tmp/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8 TMPDIR="$tmp" \
    SHOGAI_DATA_DIR="$tmp/data" SHOGAI_PORT="$port" SHOGAI_RELAY_POLL=0 SHOGAI_APP_HIDDEN=1 \
    SHOGAI_LOCAL_LLM_MIRROR=http://127.0.0.1:9 SHOGAI_UPDATE_URL=off "$@" \
    "${installed:-$tmp/Shogai.app}/Contents/MacOS/Shogai") > "$tmp/app-stdout.log" 2>&1 &
  app_pid=$!
}

# start_app [VAR=value ...]: launch_app, then wait until it serves.
start_app() {
  launch_app "$@"
  local start=$SECONDS
  until answers "$base/api/health"; do
    kill -0 "$app_pid" 2> /dev/null || { app_log >&2; cat "$tmp/app-stdout.log" >&2; die "The app exited."; }
    [ $((SECONDS - start)) -lt 60 ] || { app_log >&2; die "The app's server did not answer in 60 s."; }
    sleep 0.2
  done
}

check() {
  local server  # tmp and app_pid stay global: the EXIT trap runs after this function returns
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/shogai-app-check.XXXXXX")"
  trap 'set +e  # clean up whatever is there
    [ -z "${app_pid:-}" ] || kill -9 "$app_pid" 2> /dev/null; [ -z "${mirror_pid:-}" ] || kill "$mirror_pid" 2> /dev/null
    [ -z "${feedback_pid:-}" ] || kill "$feedback_pid" 2> /dev/null
    [ -z "${github_pid:-}" ] || kill "$github_pid" 2> /dev/null
    pkill -9 -f "${tmp##*/}/installed/Shogai.app" 2> /dev/null  # macOS opened these, not this script
    sleep 2; chmod -R u+w "$tmp"; rm -rf "$tmp" ${dmg_copy:+"$dmg_copy"}' EXIT
  mkdir -p "$tmp/home" "$tmp/data"
  ditto "$APP" "$tmp/Shogai.app"  # elsewhere than where it was built: nothing may depend on build/macos
  chmod -R a-w "$tmp/Shogai.app"  # read-only, like a signed app: any write into it fails loudly
  touch "$tmp/before"
  codesign --verify --strict --deep "$tmp/Shogai.app" || die "The copied app's signature does not verify."
  echo "Signatures verify."

  # The local model starts with the app when a job uses it (only if it is downloaded: no 700 MB download here).
  local models="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}" lport="" with_model=()
  if [ -f "$models/Qwen3.5-0.8B-Q4_K_M.gguf" ]; then
    lport="$(free_port)"
    with_model=(SHOGAI_PROVIDER_TEXT=local SHOGAI_LOCAL_LLM_URL="http://127.0.0.1:$lport/v1" SHOGAI_MODELS_DIR="$models"
      SHOGAI_LOCAL_LLM_VISION=off)
  fi
  # Feedback (TSK-009.10): the app gets a stand-in feedback service on this Mac that writes down every request it
  # receives. A fresh install has not been asked yet, so it must receive none.
  local fport
  fport="$(free_port)"
  mkdir -p "$tmp/feedback-stub"
  python3 -m http.server "$fport" --bind 127.0.0.1 --directory "$tmp/feedback-stub" 2> "$tmp/feedback-requests.log" &
  feedback_pid=$!
  local start=$SECONDS
  start_app SHOGAI_FEEDBACK_URL="http://127.0.0.1:$fport" ${with_model[@]+"${with_model[@]}"}
  echo "Server answered within $((SECONDS - start + 1)) s of launch: $(curl -fsS "$base/api/health" | cut -c1-100)…"
  server="$(listening "$port")"
  [ "$(ps -o ppid= -p "$server" | tr -d ' ')" = "$app_pid" ] || die "The server on $port was not started by the app."
  curl -fsS "$base/" | grep -q '<div id="root"' || die "The UI is not served."
  wait_until 30 "the window loads the UI" grep -q "UI loaded from $base/" "$tmp/home/Library/Logs/Shogai/shogai.log"
  echo "The window loads the UI from the bundle's server."

  local listens
  listens="$(lsof -nP -a -p "$server" -iTCP -sTCP:LISTEN -Fn | sed -n 's/^n//p' | sort -u | tr '\n' ' ')"
  [ "$listens" = "127.0.0.1:$port " ] || die "The server listens on: $listens (want only 127.0.0.1:$port)"
  [ -z "$(lsof -nP -a -p "$app_pid" -iTCP -sTCP:LISTEN)" ] || die "The app itself listens on a port."
  echo "Listens on 127.0.0.1:$port only (public page off)."
  local health route
  health="$(curl -fsS "$base/api/health")"
  [[ "$health" == *'"public_profile":false'* ]] || die "The app has the public profile on."
  for route in api/me api/public llms.txt ask.html; do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$base/$route")" = 404 ] || die "The app serves /$route (public profile)."
  done
  echo "The public profile is off: no About me, public notes, llms.txt or public page."
  [[ "$health" == *'"feedback":true'* ]] || die "Feedback is off in the app."
  curl -fsS "$base/api/feedback" | grep -q '"consent":null' || die "A fresh install has decided about feedback."
  [ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$base/api/feedback" -H 'Content-Type: application/json' \
    -d '{"rating": 5}')" = 409 ] || die "A fresh install took a rating without the user's consent."
  curl -fsS -X POST "$base/api/feedback/page" -H 'Content-Type: application/json' -d '{"template": "person"}' \
    | grep -q '"counted":false' || die "A fresh install counted a page without the user's consent."
  echo "Feedback: a fresh install asks first, and counts and takes nothing until then."

  local outside pid
  for pid in "$app_pid" "$server"; do
    outside="$(lsof -nP -p "$pid" -Fn | sed -n 's/^n//p' \
      | grep -E '^(/opt/homebrew|/usr/local|/Library/Frameworks/Python|'"$HOME"'/\.local|'"$HOME"'/\.cache|'"$ROOT"')' \
      | grep -vF "$models" || true)"
    [ -z "$outside" ] || die "Process $pid opened files outside the bundle:"$'\n'"$outside"
  done
  echo "Opened no file from Homebrew, uv, a user Python or the repository."

  local llama=""
  if [ -n "$lport" ]; then
    wait_until 90 "the local model answers on $lport" answers "http://127.0.0.1:$lport/health"
    llama="$(listening "$lport")"
    [ "$(ps -o comm= -p "$llama")" = "$(cd "$tmp/Shogai.app/Contents/Resources" && pwd -P)/app/bin/llama-server" ] \
      || die "The app started $(ps -o comm= -p "$llama"), not its own llama-server."
    listens="$(lsof -nP -a -p "$llama" -iTCP -sTCP:LISTEN -Fn | sed -n 's/^n//p' | sort -u | tr '\n' ' ')"
    [ "$listens" = "127.0.0.1:$lport " ] || die "llama-server listens on: $listens"
    curl -fsS "http://127.0.0.1:$lport/v1/chat/completions" -H 'Content-Type: application/json' \
      -d '{"messages":[{"role":"user","content":"Reply with the single word: ready"}],"max_tokens":8,"temperature":0}' \
      | grep -q '"content"' || die "llama-server gave no answer."
    echo "Local model: the app started its own llama-server (Qwen3.5-0.8B, Metal) on 127.0.0.1:$lport; it answers."
  else
    not_checked "starting the local model with the app (it is not downloaded in $models; ./scripts/local-llm.sh download)"
  fi

  # Quit (SIGTERM takes the same path as Cmd+Q): the server and the model stop, then the app.
  start=$SECONDS
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  gone "$server" || die "The server is still running after the app quit."
  [ -z "$llama" ] || gone "$llama" || die "llama-server is still running after the app quit."
  [ -z "$(listening "$port")" ] || die "Port $port is still in use after quitting."
  app_log | grep -q "Server stopped after" || { app_log | tail -20 >&2; die "The app did not stop its server cleanly."; }
  echo "Quit within $((SECONDS - start + 1)) s: server$([ -z "$llama" ] || echo " and local model") stopped, nothing left running."
  kill "$feedback_pid" 2> /dev/null && wait "$feedback_pid" 2> /dev/null || true
  feedback_pid=""
  [ ! -s "$tmp/feedback-requests.log" ] || die "The app sent to the feedback service without consent:"$'\n'"$(cat "$tmp/feedback-requests.log")"
  echo "Feedback: the stand-in feedback service received nothing (startup run included)."

  # The default data folder (TSK-009.4): outside the app, readable only by you, locked while the server runs.
  local own="$tmp/home/Library/Application Support/Shogai" data
  start_app SHOGAI_DATA_DIR=
  data="$(cd "$own/data" && pwd -P)"
  curl -fsS "$base/api/health" | grep -qF "\"data_dir\":\"$data\"" || die "The server does not use $own/data."
  for dir in "$own" "$own/data"; do
    [ "$(stat -f %Lp "$dir")" = 700 ] || die "$dir is readable by others ($(stat -f %Lp "$dir"))."
  done
  echo "Data folder: ~/Library/Application Support/Shogai/data, readable only by you."
  make_source "$tmp/src/data"
  data_command import "$tmp/src" > "$tmp/import.log" 2>&1 && die "An import ran while the server was using the data folder."
  grep -q "Another Shōgai is using" "$tmp/import.log" || { cat "$tmp/import.log" >&2; die "Wrong refusal."; }
  echo "An import is refused while the server runs."

  # Killed outright (a crash): its server notices and stops by itself.
  server="$(listening "$port")"
  start=$SECONDS
  { kill -9 "$app_pid" && wait "$app_pid"; } 2> /dev/null || true
  wait_until 10 "the server stops after the app was killed" gone "$server"
  echo "Killed with -9: the server stopped by itself within $((SECONDS - start + 1)) s."
  app_pid=""

  check_import "$own"
  check_folder "$own"
  check_native
  "$ROOT/scripts/privacy-check.sh" "$tmp/Shogai.app"  # an offline session: traffic, ports, logs (TSK-009.8)
  check_download "$own"
  check_update

  [ -z "$(find "$tmp/Shogai.app" -newer "$tmp/before" -print -quit)" ] || die "Something was written into the app."
  echo "Wrote nothing into the bundle."
  echo "Check passed."
}

# data_command import|copy FOLDER: what File > Import Data Folder… and Change Data Folder… run once the server has
# stopped, with the copied app's Python.
data_command() {
  (cd "$tmp/home" && env -i HOME="$tmp/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8 TMPDIR="$tmp" \
    SHOGAI_DATA_DIR="$tmp/home/Library/Application Support/Shogai/data" \
    SHOGAI_BACKUP_PATH="$tmp/home/Library/Application Support/Shogai/backups" SHOGAI_DESKTOP=1 \
    "$tmp/Shogai.app/Contents/Resources/python/bin/python3" -I -B -u -m shogai "$1" "$2")
}

# make_source DIR: a small data folder of 2 people, as a source checkout's data/ would be.
make_source() {
  mkdir -p "$1/people/an/sources" "$1/people/bao" "$1/settings" "$1/.cache/previews"
  echo "# An" > "$1/people/an/profile.md"
  echo "a note" > "$1/people/an/sources/note.md"
  printf '# B\xe1\xba\xa3o Y\xe1\xba\xbfn\n' > "$1/people/bao/profile.md"
  head -c 2000000 /dev/urandom > "$1/people/bao/photo.jpg"
  echo '{"text": "gemini"}' > "$1/settings/models.json"
  echo "preview" > "$1/.cache/previews/p.jpg"
}

# Import a source checkout ($tmp/src, from make_source) into the app's data folder (OWN/data): the data there is
# backed up first, the copy matches the original file for file, and the app then shows the imported people.
check_import() {
  local own="$1" report archive
  mkdir -p "$own/data/people/old-friend"
  echo "# Old friend" > "$own/data/people/old-friend/profile.md"

  report="$(data_command import "$tmp/src")" || die "The import failed: $report"
  case "$report" in "Imported 2 people"*) ;; *) die "Unexpected import report: $report" ;; esac
  archive="$(find "$own/backups" -name '*-before-import.tar.gz')"
  [ -n "$archive" ] && [ "$(stat -f %Lp "$archive")" = 600 ] || die "No private backup in $own/backups."
  tar -xOzf "$archive" ./people/old-friend/profile.md | grep -q "Old friend" || die "The backup lacks the old data."
  diff -r -x .cache -x .shogai.lock "$tmp/src/data" "$own/data" > /dev/null || die "The imported data differs from its source."
  [ ! -e "$own/data/.cache" ] && [ "$(stat -f %Lp "$own/data")" = 700 ] || die "The imported folder is not as expected."
  [ -z "$(find "$own" -maxdepth 1 -name '.data.*')" ] || die "A staging folder was left behind."
  echo "Import: the old data is backed up (readable only by you), the copy matches its source file for file."

  start_app SHOGAI_DATA_DIR=
  curl -fsS "$base/api/people" | grep -q '"an"' || die "The app does not show the imported people."
  curl -fsS "$base/api/health" | grep -q '"people":2' || die "The app counts other than 2 people."
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  app_pid=""
  echo "The app shows the 2 imported people."
}

# File > Change Data Folder…, without its sheets: the data (the 2 people check_import left in OWN/data) is copied to
# another folder, the app uses the folder named in OWN/data-folder.txt, and when that folder is gone the app says so
# instead of starting an empty database there or going back to the old one.
check_folder() {
  local own="$1" report chosen="$tmp/home/Other disk/Shogai" log="$tmp/home/Library/Logs/Shogai/shogai.log"
  report="$(data_command copy "$chosen")" || die "The copy failed: $report"
  case "$report" in "Copied 2 people"*) ;; *) die "Unexpected copy report: $report" ;; esac
  diff -r -x .cache -x .tmp -x .shogai.lock "$own/data" "$chosen" > /dev/null || die "The copied data differs from its source."
  [ "$(stat -f %Lp "$chosen")" = 700 ] || die "The copied folder is readable by others."
  chosen="$(cd "$chosen" && pwd -P)"
  echo "$chosen" > "$own/data-folder.txt"

  start_app SHOGAI_DATA_DIR=
  curl -fsS "$base/api/health" | grep -qF "\"data_dir\":\"$chosen\"" || die "The app does not use the chosen folder."
  curl -fsS "$base/api/health" | grep -q '"people":2' || die "The chosen folder shows other than 2 people."
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"

  mv "$chosen" "$tmp/unplugged"
  launch_app SHOGAI_DATA_DIR=
  wait_until 30 "the app reports the missing data folder" grep -q "server did not start: your data folder.*is not there" "$log"
  [ ! -e "$chosen" ] && [ -z "$(listening "$port")" ] || die "The app started without its chosen data folder."
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  app_pid=""
  rm "$own/data-folder.txt"
  echo "Chosen data folder: the copy matches, the app uses it, and does not start without it."
}

# download_is STATE: the local model's download is in STATE (ready, downloading, failed, ...), as the app reports it.
download_is() {
  [ "$(curl -fsS "$base/api/models/local/download" | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')" = "$1" ]
}

# The local model's download (TSK-009.5), from scripts/model-mirror.py serving the files already downloaded on this
# Mac at Hugging Face's paths, with the connection cut after 100 MB. The app's window starts it by itself (its setup
# screen), the cut shows as a failure, a retry resumes where it stopped, the files pass the SHA256 check into the
# default folder (Application Support/Shogai/models), and the model then starts by itself, with vision.
check_download() {
  local own="$1" cache="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}" mport lport llama start
  local model="Qwen3.5-0.8B-Q4_K_M.gguf" mmproj="Qwen3.5-0.8B-mmproj-F16.gguf"
  if [ ! -f "$cache/$model" ] || [ ! -f "$cache/$mmproj" ]; then
    not_checked "the model download ($cache lacks $model or $mmproj to serve; ./scripts/local-llm.sh download)"
    return
  fi
  # The app refuses a download without room for it plus 200 MB (backend/shogai/model_download.py).
  local need=$(((737504352 + 209715200) / 1000000 + 50)) free
  free=$(($(df -k "$tmp" | awk 'NR == 2 { print $4 }') * 1024 / 1000000))
  if [ "$free" -lt "$need" ]; then
    not_checked "the model download (it needs $need MB free on the disk of $tmp, $free MB are)"
    return
  fi
  mport="$(free_port)"
  lport="$(free_port)"
  "$tmp/Shogai.app/Contents/Resources/python/bin/python3" -I -B "$ROOT/scripts/model-mirror.py" --port "$mport" \
    --rate 300 --cut-after 100000000 "$model=$cache/$model" "mmproj-F16.gguf=$cache/$mmproj" > "$tmp/mirror.log" 2>&1 &
  mirror_pid=$!
  wait_until 10 "the mirror listens" grep -q '^port' "$tmp/mirror.log"

  start=$SECONDS
  start_app SHOGAI_DATA_DIR= SHOGAI_LOCAL_LLM_MIRROR="http://127.0.0.1:$mport" SHOGAI_PROVIDER_TEXT=local \
    SHOGAI_LOCAL_LLM_URL="http://127.0.0.1:$lport/v1"
  wait_until 60 "the setup screen starts the download" grep -q "^GET $model from 0" "$tmp/mirror.log"
  wait_until 60 "the cut download fails" download_is failed
  curl -fsS "$base/api/models/local/download" | grep -q 'connection to Hugging Face failed' \
    || die "The failure does not say what went wrong: $(curl -fsS "$base/api/models/local/download")"
  echo "Model download: the app's setup screen started it; a cut connection shows as a failure with a retry."

  curl -fsS -X POST "$base/api/models/local/download" -o /dev/null || die "Retry refused."
  wait_until 120 "the download completes" download_is ready
  grep -q "^GET $model from 100000000" "$tmp/mirror.log" || { cat "$tmp/mirror.log" >&2; die "The retry did not resume."; }
  cmp -s "$cache/$model" "$own/models/$model" && cmp -s "$cache/$mmproj" "$own/models/$mmproj" \
    || die "The downloaded files differ from the originals."
  [ -z "$(find "$own/models" -name '*.part')" ] || die "A partial file was left in $own/models."
  echo "Model download: the retry resumed at 100 MB; both files passed their SHA256 into Application Support/Shogai/models."

  wait_until 90 "the downloaded model starts" answers "http://127.0.0.1:$lport/health"
  curl -fsS "http://127.0.0.1:$lport/props" | grep -q '"vision": *true' || die "The model started without vision."
  llama="$(listening "$lport")"
  echo "Model download: done in $((SECONDS - start)) s; the model then started by itself, with vision."

  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  gone "$llama" || die "llama-server is still running after the app quit."
  app_pid=""
  { kill "$mirror_pid" && wait "$mirror_pid"; } 2> /dev/null || true
  mirror_pid=""
}

# open_app VAR=value ...: start `installed` as the Finder does (sets app_pid, port, base), so that macOS asks the app itself,
# not the terminal this runs in, for any permission it needs: a prompt would hold the check up.
open_app() {
  local vars=() var
  port="$(free_port)"
  base="http://127.0.0.1:$port"
  for var in HOME="$tmp/home" SHOGAI_PORT="$port" SHOGAI_RELAY_POLL=0 SHOGAI_APP_HIDDEN=1 \
    SHOGAI_LOCAL_LLM_MIRROR=http://127.0.0.1:9 "$@"; do
    vars+=(--env "$var")
  done
  open -n -g "${vars[@]}" "$installed"
  wait_until 60 "the app opens" answers "$base/api/health"
  app_pid="$(app_of "$port")"
}

# app_of PORT: the app whose server listens there.
app_of() { ps -o ppid= -p "$(listening "$1")" | tr -d ' '; }

# app_version APP: the version a copy of the app is.
app_version() { tr -d '[:space:]' < "$1/Contents/Resources/app/VERSION"; }

# serves VERSION: the app on $base runs that version and is ready.
serves() { curl -fsS "$base/api/health" 2> /dev/null | grep -q "\"version\":\"$1\""; }

# update_is PHASE: the update is in PHASE (available, downloading, ready, ...), as the app reports it.
update_is() { curl -fsS "$base/api/update" | grep -q "\"phase\":\"$1\""; }

# post PATH [JSON]: call the app's API.
post() { curl -fsS -X POST "$base/api/$1" -H 'Content-Type: application/json' -d "${2:-}" -o /dev/null; }

# The app updates itself (backend/shogai/updates.py, desktop/src/update.rs): a copy of it is offered this same build as
# version 99.0.0, in a DMG as dmg() makes them, by a stand-in for GitHub on this Mac and signed with a key made here,
# which both trust. First with Restart to update: the new version takes its place and opens by itself, with the same
# data folder. Then by quitting: the new version is there the next time. Then with a version that can't start: the app
# goes back to the one before.
check_update() {
  local sign=(uv run --quiet --project "$ROOT/backend" python "$ROOT/scripts/update-feed.py") site="$tmp/github"
  local new="$tmp/new/Shogai.app" updates="$tmp/home/Library/Application Support/Shogai/updates" uport old_pid keys code
  local with=(SHOGAI_DATA_DIR="$tmp/update data")
  installed="$tmp/installed/Shogai.app"
  mkdir -p "$site" "$tmp/new" "$tmp/installed"
  "${sign[@]}" key create --key "$tmp/update-key" --trust "$tmp/update_keys.txt" > /dev/null
  keys="Contents/Resources/app/backend/shogai/update_keys.txt"

  ditto "$APP" "$new"
  cp "$tmp/update_keys.txt" "$new/$keys"
  echo 99.0.0 > "$new/Contents/Resources/app/VERSION"
  plutil -replace CFBundleShortVersionString -string 99.0.0 "$new/Contents/Info.plist"
  # The new version opens through Launch Services, not from here. If it did not get this check's settings, it would open
  # this user's own data: so it starts only with them.
  mv "$new/Contents/MacOS/Shogai" "$new/Contents/MacOS/Shogai-app"
  cat > "$new/Contents/MacOS/Shogai" <<GUARD
#!/bin/sh
if [ "\$HOME" != "$tmp/home" ] || [ "\$SHOGAI_DATA_DIR" != "$tmp/update data" ]; then
  echo "HOME=\$HOME SHOGAI_DATA_DIR=\$SHOGAI_DATA_DIR" > "$tmp/wrong-settings"
  exit 1
fi
exec "\$(dirname "\$0")/Shogai-app"
GUARD
  chmod +x "$new/Contents/MacOS/Shogai"
  codesign --force --sign - "$new/Contents/MacOS/Shogai-app" 2> /dev/null
  codesign --force --sign - "$new" 2> /dev/null || die "codesign failed on the new version."
  pack "$new" "$site/Shogai-99.0.0-arm64.dmg" "Shogai 99.0.0"

  uport="$(free_port)"
  echo "- A made-up change" > "$tmp/news.md"
  "${sign[@]}" make --key "$tmp/update-key" --dmg "$site/Shogai-99.0.0-arm64.dmg" --app "$new" --notes "$tmp/news.md" \
    --url "http://127.0.0.1:$uport/Shogai-99.0.0-arm64.dmg" --page https://example.com/ --out "$site/update.json"
  python3 -m http.server "$uport" --bind 127.0.0.1 --directory "$site" > /dev/null 2> "$tmp/github.log" &
  github_pid=$!
  wait_until 10 "the stand-in for GitHub listens" answers "http://127.0.0.1:$uport/update.json"
  with+=(SHOGAI_UPDATE_URL="http://127.0.0.1:$uport/update.json")

  install_old  # --- Restart to update
  open_app "${with[@]}"
  post people '{"name": "Mai"}' || die "Could not add a person."
  post update/check || die "The check for updates failed."
  curl -fsS "$base/api/update" | grep -q '"by_hand":null' \
    || die "The app can't replace itself here: $(curl -fsS "$base/api/update")"
  update_is available || die "Version 99.0.0 is not offered."
  post update/download '{"version": "99.0.0"}' || die "The download was refused."
  wait_until 60 "the update is downloaded and checked" update_is ready
  ! mount | grep -qF "${tmp##*/}" || die "The update's disk image is still mounted."
  old_pid="$app_pid"
  post update/restart '{"version": "99.0.0"}' || die "Restart to update was refused."
  wait_until 30 "the old version quits" gone "$old_pid"
  app_pid=""
  wait_until 60 "the new version opens by itself" serves 99.0.0
  [ ! -e "$tmp/wrong-settings" ] || die "The new version was opened without the old one's settings: $(cat "$tmp/wrong-settings")"
  app_pid="$(app_of "$port")"
  [ "$(app_version "$installed")" = 99.0.0 ] || die "The new version is not where the old one was."
  codesign --verify --strict --deep "$installed" || die "The installed update's signature does not verify."
  ! xattr -r "$installed" | grep -q com.apple.quarantine || die "The update is quarantined: macOS would ask for Open Anyway."
  curl -fsS "$base/api/people" | grep -q '"Mai"' || die "The new version has other data."
  curl -fsS "$base/api/update" | grep -q "\"updated_from\":\"$VERSION\"" || die "The new version does not say it is an update."
  wait_until 10 "the old version is deleted" test ! -e "$updates/previous" -a ! -e "$updates/old"
  [ ! -e "$updates/ready" ] && [ -z "$(ls "$updates/download")" ] || die "The update left files behind in $updates."
  kill -TERM "$app_pid"
  wait_until 30 "the new version quits" gone "$app_pid"
  app_pid=""
  echo "Update: Restart to update put the new version in place of the old one; it opened by itself with the same data."

  install_old  # --- Later: when the user quits
  rm -rf "$updates"
  start_app "${with[@]}"
  post update/check && post update/download '{"version": "99.0.0"}' || die "The second update was refused."
  wait_until 60 "the update is downloaded and checked" update_is ready
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  app_pid=""
  [ "$(app_version "$installed")" = 99.0.0 ] || die "Quitting did not install the downloaded update."
  sleep 1
  [ -z "$(listening "$port")" ] || die "The app opened again after the user quit it."
  start_app "${with[@]}"
  serves 99.0.0 || die "The new version does not run."
  kill -TERM "$app_pid"
  wait_until 30 "the new version quits" gone "$app_pid"
  app_pid=""
  echo "Update: a downloaded update goes in when the user quits, and runs the next time."

  install_old  # --- A version that can't start
  rm -rf "$updates"
  open_app "${with[@]}"
  old_pid="$app_pid"
  mkdir "$updates/ready"
  ditto "$new" "$updates/ready/Shogai.app"
  code="$updates/ready/Shogai.app/Contents/Resources/app/backend/shogai"
  rm "$code"/__pycache__/__main__.*
  echo 'raise SystemExit("cannot start, on purpose")' > "$code/__main__.py"
  codesign --force --sign - "$updates/ready/Shogai.app" 2> /dev/null || die "codesign failed on the broken version."
  echo 99.0.0 > "$updates/restart"
  wait_until 30 "the old version quits" gone "$old_pid"
  app_pid=""
  wait_until 60 "the app goes back to the version that works" serves "$VERSION"
  app_pid="$(app_of "$port")"
  [ "$(app_version "$installed")" = "$VERSION" ] || die "The version that can't start is still installed."
  codesign --verify --strict --deep "$installed" || die "The signature of the version it went back to does not verify."
  curl -fsS "$base/api/people" | grep -q '"Mai"' || die "The version it went back to has other data."
  post update/check || die "The check for updates failed."
  curl -fsS "$base/api/update" | grep -q "99.0.0 did not start on this Mac" || die "A version that can't start is offered again."
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  app_pid=""
  echo "Update: after a version that can't start, the app goes back to the one before and does not offer it again."
  { kill "$github_pid" && wait "$github_pid"; } 2> /dev/null || true
  github_pid=""
  installed=""
}

# install_old: this build, trusting the check's key, where the app under check_update is installed.
install_old() {
  rm -rf "$installed"
  ditto "$APP" "$installed"
  cp "$tmp/update_keys.txt" "$installed/Contents/Resources/app/backend/shogai/update_keys.txt"
  codesign --force --sign - "$installed" 2> /dev/null || die "codesign failed on the old version."
}

# The bundled native programs, run with an empty environment like the app above.
check_native() {
  local res clean=(env -i HOME="$tmp/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin)
  res="$(cd "$tmp/Shogai.app/Contents/Resources" && pwd -P)"  # as the backend sees it: /var is /private/var
  # A HEIC photo, written by pillow-heif from the development environment (the app itself cannot encode HEIC).
  uv run --quiet --project "$ROOT/backend" python -c '
import sys, pillow_heif
from PIL import Image
pillow_heif.register_heif_opener()
Image.new("RGB", (300, 200), (200, 100, 50)).save(sys.argv[1], format="HEIF")' "$tmp/photo.heic"

  "${clean[@]}" "$res/app/bin/heic2png" "$tmp/photo.heic" "$tmp/photo.png" --max-size 150 > /dev/null \
    || die "The bundled heic2png failed."
  [ "$(head -c 4 "$tmp/photo.png" | xxd -p)" = 89504e47 ] || die "heic2png wrote no PNG."
  local size
  size="$("${clean[@]}" "$res/python/bin/python3" -I -B -c '
import sys
import shogai.photo_meta  # registers pi-heif with Pillow
from PIL import Image
from shogai import heic
from shogai.config import load_settings
with Image.open(sys.argv[1]) as png, Image.open(sys.argv[2]) as photo:
    photo.load()
    print(png.size, photo.size, heic.converter(load_settings()))' "$tmp/photo.png" "$tmp/photo.heic")"
  [ "$size" = "(150, 100) (300, 200) $res/app/bin/heic2png" ] || die "HEIC check: got $size"
  echo "HEIC: the bundled heic2png converts (the backend picks it) and pi-heif decodes in Python."

  "${clean[@]}" "$res/app/bin/llama-server" --list-devices 2>&1 | grep -q 'MTL0' \
    || die "The bundled llama-server sees no Metal GPU."
  echo "llama-server sees the Metal GPU."
}

# pack APP FILE NAME: a DMG with APP and a link to /Applications to drag it onto, compressed with LZFSE (macOS 10.11
# and later). Installed apps take their update out of it (backend/shogai/updates.py), so older versions must be able to
# read what later ones publish: Shogai.app stays at its top.
pack() {
  local stage="$2.stage"
  rm -rf "$stage" "$2"
  mkdir -p "$stage"
  ditto "$1" "$stage/Shogai.app"
  ln -s /Applications "$stage/Applications"
  hdiutil create -quiet -volname "$3" -srcfolder "$stage" -fs HFS+ -format ULFO "$2"
  rm -rf "$stage"
}

# dmg: the file users download, verified, and its SHA256 written beside it. Signed only with a Developer ID: macOS 15
# assesses a signed DMG that is quarantined when it is opened, and refuses an ad hoc signature there with a
# "could not verify" dialog whose default-looking button is Move to Trash (TSK-009.9), while an unsigned DMG
# opens and leaves the check to the app inside it, which Open Anyway allows.
dmg() {
  rm -f "$DMG.sha256"
  pack "$APP" "$DMG" "Shogai $VERSION"
  [ "$IDENTITY" = - ] || codesign --force --sign "$IDENTITY" --timestamp "$DMG"
  hdiutil verify -quiet "$DMG" || die "$DMG does not verify."
  (cd "$OUT" && shasum -a 256 "$(basename "$DMG")" > "$(basename "$DMG").sha256")
  echo "Built $DMG ($(du -h "$DMG" | cut -f1)), SHA256 $(cut -c1-16 "$DMG.sha256")…"
}

# check_dmg: open the DMG as a user would (read-only, not in Finder), check what it holds, copy the app out of it as
# dragging it to Applications does, and run the whole check on that copy.
check_dmg() {
  local mnt copy="$OUT/from-dmg" verdict
  dmg_copy="$copy"  # removed with the check's other files, also when it fails
  if [ "$IDENTITY" = - ]; then
    case "$(codesign -d "$DMG" 2>&1 || true)" in  # exits 1 for an unsigned file: read what it says
      *"not signed at all"*) ;;
      *) die "$DMG is signed: an ad hoc DMG is refused (Move to Trash) when a downloaded copy is opened." ;;
    esac
    echo "The DMG is unsigned, as it must be while the app is signed ad hoc."
  else
    codesign --verify --strict "$DMG" || die "$DMG's signature does not verify."
  fi
  mnt="$(mktemp -d "${TMPDIR:-/tmp}/shogai-dmg.XXXXXX")"
  hdiutil attach -quiet -nobrowse -noautoopen -readonly -mountpoint "$mnt" "$DMG" || die "$DMG does not open."
  [ "$(ls "$mnt" | tr '\n' ' ')" = "Applications Shogai.app " ] && [ "$(readlink "$mnt/Applications")" = /Applications ] \
    || { ls -la "$mnt" >&2; hdiutil detach -quiet "$mnt"; die "The DMG should hold Shogai.app and a link to /Applications."; }
  rm -rf "$copy"
  mkdir -p "$copy"
  ditto "$mnt/Shogai.app" "$copy/Shogai.app"
  hdiutil detach -quiet "$mnt" && rmdir "$mnt"
  diff -r "$APP" "$copy/Shogai.app" > /dev/null || die "The app in the DMG differs from the one built."
  codesign --verify --strict --deep "$copy/Shogai.app" || die "The app copied out of the DMG does not verify."
  echo "The DMG holds the built app, file for file, and a link to /Applications."
  verdict="$(spctl --assess --type execute "$copy/Shogai.app" 2>&1 && echo accepted || true)"
  case "$verdict" in
    *accepted*) echo "Gatekeeper accepts the app." ;;
    *) echo "Gatekeeper rejects the app (${verdict%%$'\n'*}): expected until it is signed with a Developer ID and" \
      "notarized; downloaded, it needs System Settings > Privacy & Security > Open Anyway." ;;
  esac
  APP="$copy/Shogai.app"
  check
}

build
case "$MODE" in
  check) check ;;
  dmg) dmg && check_dmg ;;
esac
exit 0
