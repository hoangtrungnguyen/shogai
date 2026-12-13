#!/usr/bin/env bash
# Build Shogai.app for macOS (TSK-009). Spike stage (TSK-009.1): the bundle holds its own Python and the backend's
# locked dependencies, so it runs on a Mac with no Homebrew, Python, uv or Node. Not yet in it: heic2png, llama-server
# (TSK-009.2), the launcher that opens the UI (TSK-009.3), signing and the DMG (TSK-009.6).
#
#   ./scripts/macos-app.sh            build build/macos/Shogai.app
#   ./scripts/macos-app.sh check      build, then start the bundled backend from a copy of the app with an empty
#                                     environment and check it serves the UI and API from the bundle alone
#
# Layout: Contents/Resources/python is a relocatable CPython (python-build-standalone, as uv installs it) with the
# dependencies of backend/uv.lock in its site-packages; Contents/Resources/app mirrors the repository (backend/shogai,
# frontend/dist, scripts/local-llm.sh, VERSION), so the backend finds its files the way it does from source. A .pth
# file puts app/backend on the import path, so `python3 -I -B -m shogai` runs it from anywhere.
#
# Needs (build machine only): uv, npm. Apple Silicon (arm64) only for now.
#
# Environment (all optional):
#   SHOGAI_APP_PYTHON   Python version for the bundle (default 3.13, as in the Dockerfile)
#   SHOGAI_APP_OUT      output folder (default build/macos)
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-build}"
case "$MODE" in
  build | check) ;;
  -h | --help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

  # --- Nothing in it may point at the build machine.
  local bad
  bad="$(find "$APP" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 \
    | xargs -0 otool -L 2> /dev/null | grep -E '^\s+(/opt/homebrew|/usr/local|/Users/|/Library/Frameworks/Python)' || true)"
  [ -z "$bad" ] || die "The bundle links to files outside it and the system:"$'\n'"$bad"
  # ...nor name it: a path with the builder's user name would ship to every user.
  bad="$(grep -rlF -e "$HOME" -e "$ROOT" "$APP" || true)"
  [ -z "$bad" ] || die "Files in the bundle name this Mac's folders:"$'\n'"$bad"

  echo "Built $APP ($(du -sh "$APP" | cut -f1))"
}

# Start a copy of the app with an empty environment (no Homebrew, uv or user Python on PATH, a fresh HOME and data
# folder) and check it serves the API and UI from the bundle alone, on 127.0.0.1 only.
tmp="" pid=""
check() {
  local port base log  # tmp and pid stay global: the EXIT trap runs after this function returns
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/shogai-app-check.XXXXXX")"
  trap 'kill "${pid:-}" 2> /dev/null || true; wait "${pid:-}" 2> /dev/null || true; chmod -R u+w "$tmp"; rm -rf "$tmp"' EXIT
  mkdir -p "$tmp/home" "$tmp/data"
  ditto "$APP" "$tmp/Shogai.app"  # elsewhere than where it was built: nothing may depend on build/macos
  chmod -R a-w "$tmp/Shogai.app"  # read-only, like a signed app: any write into it fails loudly
  port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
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
  echo "Wrote nothing into the bundle. Check passed."
}

build
[ "$MODE" = check ] && check
exit 0
