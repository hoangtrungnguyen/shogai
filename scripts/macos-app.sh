#!/usr/bin/env bash
# Build Shogai.app for macOS (TSK-009). The bundle holds its own Python with the backend's locked dependencies
# (TSK-009.1), and heic2png with libheif and llama-server built from pinned sources by scripts/macos-native.sh
# (TSK-009.2), so it runs on a Mac with no Homebrew, Python, uv, Node or Rust. Every binary is signed. Not yet in it:
# the launcher that opens the UI (TSK-009.3), Developer ID signing, notarization and the DMG (TSK-009.6).
#
#   ./scripts/macos-app.sh            build build/macos/Shogai.app
#   ./scripts/macos-app.sh check      build, then check a copy of the app with an empty environment: the backend
#                                     serves the UI and API from the bundle alone, the bundled HEIC decoders and
#                                     llama-server work (with the model, when it is downloaded), signatures hold
#
# Layout: Contents/Resources/python is a relocatable CPython (python-build-standalone, as uv installs it) with the
# dependencies of backend/uv.lock in its site-packages; Contents/Resources/app mirrors the repository (backend/shogai,
# frontend/dist, scripts/local-llm.sh, VERSION), so the backend finds its files the way it does from source, plus
# bin/ (heic2png, llama-server) and lib/ (libheif, libde265), which the backend and local-llm.sh use first. A .pth
# file puts app/backend on the import path, so `python3 -I -B -m shogai` runs it from anywhere. Licences of everything
# shipped: Contents/Resources/licenses.
#
# Needs (build machine only): uv, npm, and what scripts/macos-native.sh needs (git, cargo, Xcode command line tools).
# Apple Silicon (arm64), macOS 14 or later.
#
# Environment (all optional):
#   SHOGAI_APP_PYTHON     Python version for the bundle (default 3.13, as in the Dockerfile)
#   SHOGAI_APP_OUT        output folder (default build/macos)
#   SHOGAI_SIGN_IDENTITY  codesign identity (default "-": ad hoc, for this Mac). A Developer ID identity also turns
#                         on the hardened runtime and a secure timestamp, as notarization requires (TSK-009.6)
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-build}"
case "$MODE" in
  build | check) ;;
  -h | --help) sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: build, check)" ;;
esac

[ "$(uname -s)" = Darwin ] || die "Builds the macOS app: run it on a Mac."
[ "$(uname -m)" = arm64 ] || die "Apple Silicon only for now (this Mac is $(uname -m))."
command -v uv > /dev/null || die "uv is needed to build the app: https://docs.astral.sh/uv/"
command -v npm > /dev/null || die "npm is needed to build the UI."

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY_VERSION="${SHOGAI_APP_PYTHON:-3.13}"
OUT="${SHOGAI_APP_OUT:-$ROOT/build/macos}"
APP="$OUT/Shogai.app"
RES="$APP/Contents/Resources"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
IDENTITY="${SHOGAI_SIGN_IDENTITY:--}"
NATIVE_OUT="$ROOT/build/native/out"

build() {
  echo "Building $APP (Shōgai $VERSION, Python $PY_VERSION, arm64)"
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS" "$RES/app/backend" "$RES/app/frontend" "$RES/app/scripts"

  # --- Python: a managed (relocatable) CPython; never the system's or Homebrew's.
  uv python install --quiet "$PY_VERSION"
  local src
  src="$(uv python find --managed-python "$PY_VERSION")"
  src="$(cd "$(dirname "$src")/.." && pwd -P)"
  cp -R "$src" "$RES/python"
  local py="$RES/python/bin/python3"
  local minor
  minor="$("$py" -I -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
  local stdlib="$RES/python/lib/python$minor"
  # Not used by the app: the test suite, Tk, IDLE, pip's bootstrap.
  rm -rf "$stdlib/test" "$stdlib/idlelib" "$stdlib/tkinter" "$stdlib/turtledemo" "$stdlib/ensurepip" \
    "$RES/python/lib/tcl"* "$RES/python/lib/tk"* "$RES/python/lib/itcl"* "$RES/python/lib/thread"* \
    "$RES/python/share" "$RES/python/include"
  find "$RES/python" -name __pycache__ -type d -prune -exec rm -rf {} +
  # uv stamps this Mac's install path into its copy: give libpython a relative install name again (then re-sign
  # ad hoc: arm64 runs no unsigned code) and put back python-build-standalone's neutral prefix in sysconfig.
  install_name_tool -id "@rpath/libpython$minor.dylib" "$RES/python/lib/libpython$minor.dylib" 2> /dev/null
  codesign --force --sign - "$RES/python/lib/libpython$minor.dylib" 2> /dev/null
  local sysconfig
  for sysconfig in "$stdlib"/_sysconfigdata_*.py; do
    SRC="$src" perl -pi -e 's/\Q$ENV{SRC}\E/\/install/g' "$sysconfig"
  done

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

  # --- Licences: the native programs' texts, and each Python package's (its dist-info keeps its own files).
  mkdir -p "$RES/licenses"
  cp -R "$NATIVE_OUT/licenses/" "$RES/licenses/native"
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

  # --- Bundle skeleton. The executable is a stand-in until the launcher (TSK-009.3).
  cat > "$APP/Contents/MacOS/shogai-server" <<'SH'
#!/bin/sh
# Start the bundled backend (TSK-009.1 stand-in for the launcher). -I: ignore PYTHON* variables and the user's site
# packages; -B: never write bytecode into the signed bundle.
RES="$(cd "$(dirname "$0")/../Resources" && pwd -P)"
exec "$RES/python/bin/python3" -I -B -m shogai "$@"
SH
  chmod +x "$APP/Contents/MacOS/shogai-server"
  cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Shōgai</string>
  <key>CFBundleDisplayName</key><string>Shōgai</string>
  <key>CFBundleIdentifier</key><string>app.shogai.Shogai</string>
  <key>CFBundleExecutable</key><string>shogai-server</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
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

# Sign every Mach-O file (Python, its extension modules, libheif, heic2png, llama-server), then the app, which seals
# all other files. Ad hoc by default: enough to run on this Mac (Apple Silicon runs no unsigned code). The hardened
# runtime only comes with a real identity: with ad hoc signatures it refuses to load libpython ("different Team IDs").
sign() {
  local flags=(--force --sign "$IDENTITY")
  [ "$IDENTITY" = - ] || flags+=(--options runtime --timestamp)
  local file count=0
  while IFS= read -r -d '' file; do
    if file -b "$file" | grep -q '^Mach-O'; then
      codesign "${flags[@]}" "$file" 2> /dev/null || die "codesign failed on $file"
      count=$((count + 1))
    fi
  done < <(find "$RES" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0)
  codesign "${flags[@]}" "$APP" 2> /dev/null || die "codesign failed on $APP"
  codesign --verify --strict --deep "$APP" || die "The app's signature does not verify."
  echo "Signed $count binaries and the app."
}

# Start a copy of the app with an empty environment (no Homebrew, uv or user Python on PATH, a fresh HOME and data
# folder) and check it serves the API and UI from the bundle alone, on 127.0.0.1 only.
tmp="" pid="" llama=""
free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
check() {
  local port base log  # tmp and the pids stay global: the EXIT trap runs after this function returns
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/shogai-app-check.XXXXXX")"
  trap 'kill ${pid:-} ${llama:-} 2> /dev/null || true; wait 2> /dev/null || true; chmod -R u+w "$tmp"; rm -rf "$tmp"' EXIT
  mkdir -p "$tmp/home" "$tmp/data"
  ditto "$APP" "$tmp/Shogai.app"  # elsewhere than where it was built: nothing may depend on build/macos
  chmod -R a-w "$tmp/Shogai.app"  # read-only, like a signed app: any write into it fails loudly
  port="$(free_port)"
  base="http://127.0.0.1:$port"
  log="$tmp/server.log"
  (cd "$tmp/home" && exec env -i HOME="$tmp/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8 TMPDIR="$tmp" \
    SHOGAI_DATA_DIR="$tmp/data" SHOGAI_PORT="$port" SHOGAI_PUBLIC_PORT=0 SHOGAI_RELAY_POLL=0 \
    "$tmp/Shogai.app/Contents/MacOS/shogai-server") > "$log" 2>&1 &
  pid=$!
  local start=$SECONDS
  until curl -fsS "$base/api/health" > /dev/null 2>&1; do
    kill -0 "$pid" 2> /dev/null || { cat "$log" >&2; die "The bundled backend exited."; }
    [ $((SECONDS - start)) -lt 60 ] || { cat "$log" >&2; die "The bundled backend did not answer in 60 s."; }
    sleep 0.2
  done
  echo "Started in $((SECONDS - start)) s or less: $(curl -fsS "$base/api/health")"
  curl -fsS "$base/" | grep -q '<div id="root"' || die "The UI is not served."
  echo "UI served from the bundle."

  local listens
  listens="$(lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN -Fn | sed -n 's/^n//p' | sort -u | tr '\n' ' ')"
  [ "$listens" = "127.0.0.1:$port " ] || die "Listens on: $listens (want only 127.0.0.1:$port)"
  echo "Listens on 127.0.0.1:$port only."

  local outside
  outside="$(lsof -nP -p "$pid" -Fn | sed -n 's/^n//p' \
    | grep -E '^(/opt/homebrew|/usr/local|/Library/Frameworks/Python|'"$HOME"'/\.local|'"$HOME"'/\.cache|'"$ROOT"')' \
    || true)"
  [ -z "$outside" ] || die "The bundled backend opened files outside the bundle:"$'\n'"$outside"
  echo "Opened no file from Homebrew, uv, a user Python or the repository."
  [ -z "$(find "$tmp/Shogai.app" -newer "$log" -print -quit)" ] || die "Something was written into the app bundle."
  echo "Wrote nothing into the bundle."

  codesign --verify --strict --deep "$tmp/Shogai.app" || die "The copied app's signature does not verify."
  echo "Signatures verify."
  check_native
  echo "Check passed."
}

# The bundled native programs, run with an empty environment like the backend above.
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
  local models="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}" lport
  if [ ! -f "$models/Qwen3.5-0.8B-Q4_K_M.gguf" ]; then
    echo "llama-server: sees the Metal GPU. Model not downloaded ($models): serving not checked."
    return 0
  fi
  lport="$(free_port)"
  "${clean[@]}" SHOGAI_MODELS_DIR="$models" SHOGAI_LOCAL_LLM_PORT="$lport" SHOGAI_LOCAL_LLM_VISION=off \
    "$res/app/scripts/local-llm.sh" serve > "$tmp/llama.log" 2>&1 &
  llama=$!
  local start=$SECONDS
  until curl -fsS "http://127.0.0.1:$lport/health" > /dev/null 2>&1; do
    kill -0 "$llama" 2> /dev/null || { tail -20 "$tmp/llama.log" >&2; die "The bundled llama-server exited."; }
    [ $((SECONDS - start)) -lt 60 ] || { tail -20 "$tmp/llama.log" >&2; die "llama-server did not answer in 60 s."; }
    sleep 0.2
  done
  local exe answer
  exe="$(ps -o comm= -p "$(lsof -nP -t -iTCP:"$lport" -sTCP:LISTEN | head -1)")"
  [ "$exe" = "$res/app/bin/llama-server" ] || die "local-llm.sh started $exe, not the bundled llama-server."
  answer="$(curl -fsS "http://127.0.0.1:$lport/v1/chat/completions" -H 'Content-Type: application/json' \
    -d '{"messages":[{"role":"user","content":"Reply with the single word: ready"}],"max_tokens":8,"temperature":0}')"
  echo "$answer" | grep -q '"content"' || die "llama-server gave no answer: $answer"
  kill "$llama"; wait "$llama" 2> /dev/null || true; llama=""
  echo "llama-server: local-llm.sh starts the bundled one, which loads Qwen3.5-0.8B on Metal and answers."
}

build
[ "$MODE" = check ] && check
exit 0
