#!/usr/bin/env bash
# Build Shōgai as an Ubuntu app: one .deb package with everything in it, like the Mac app (scripts/macos-app.sh). It
# holds its own Python with the backend's locked dependencies, heic2png with libheif, llama-server (CPU), and the
# app's window (desktop/, Tauri with Ubuntu's WebKitGTK), which starts the backend and shows its UI.
#
#   ./scripts/ubuntu-app.sh            build build/ubuntu/shogai_<version>_amd64.deb
#   ./scripts/ubuntu-app.sh check      build, then unpack the package elsewhere, run the app from there with an empty
#                                      environment on a screen of its own (Xvfb), and check it: its window loads the
#                                      UI, it listens on 127.0.0.1 only, quits cleanly, opens once, keeps its data
#                                      private, imports a data folder, keeps it in another folder, converts HEIC photos, keeps the Gemini key in
#                                      the keyring; and, if the local model is downloaded, runs it and downloads it
#                                      from this computer in place of Hugging Face. Then, on a clean Ubuntu in memory
#                                      (scripts/ubuntu-rehearsal.sh), install it and let it update itself
#   ./scripts/ubuntu-app.sh clean      delete what the builds left (build/ubuntu, build/native-linux)
#
# Install, update by hand and remove (each version replaces the one before; your data stays where it is). Once
# installed, it offers newer versions itself: scripts/publish-ubuntu.sh publishes them.
#   sudo apt install ./build/ubuntu/shogai_<version>_amd64.deb      (--reinstall for a new build of the same version)
#   sudo apt remove shogai
#
# Installed: /opt/shogai (python/, app/, licenses/ as in the Mac app's Contents/Resources, and the program shogai),
# /usr/bin/shogai, the menu entry and icons. Yours: ~/.local/share/shogai (data/, backups/, models/, webview/) and the
# log ~/.local/state/shogai/shogai.log.
#
# Needs (build machine only): git, curl, zstd, uv, npm, cargo, a C compiler and WebKitGTK's headers:
#   sudo apt install build-essential curl git zstd pkg-config cargo npm libwebkit2gtk-4.1-dev     (uv: docs.astral.sh/uv)
# The C++ parts are built with a pinned Zig from PyPI, so they run on older Ubuntu versions too; the window needs the
# Ubuntu version it was built on, or a later one. check also needs xvfb, lsof and (for the key) gnome-keyring.
# The first build takes a few minutes and about 5 GB in build/; later ones reuse the native parts.
#
# Environment (all optional):
#   SHOGAI_APP_OUT     output folder (default build/ubuntu)
#   SHOGAI_NATIVE_DIR  folder for the native parts (default build/native-linux)
#   SHOGAI_LOCAL_LLM_FALLBACK  put into the app: the address of a computer that shares the local model
#                      (scripts/share-model.sh), for when the app can't download it from Hugging Face
#   SHOGAI_MODELS_DIR  check: where the local model is (default ~/.cache/shogai/models)
#   SHOGAI_CHECK_ALL   1: a check this computer cannot run fails instead of being skipped with a note
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-build}"
case "$MODE" in
  build | check | clean) ;;
  -h | --help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: build, check, clean)" ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${SHOGAI_APP_OUT:-$ROOT/build/ubuntu}"
NATIVE="${SHOGAI_NATIVE_DIR:-$ROOT/build/native-linux}"
if [ "$MODE" = clean ]; then
  rm -rf "$OUT" "$NATIVE"
  echo "Deleted $OUT and $NATIVE"
  exit 0
fi

[ "$(uname -s)" = Linux ] || die "Builds the Ubuntu app: run it on Ubuntu."
[ "$(uname -m)" = x86_64 ] || die "x86_64 only for now (this computer is $(uname -m))."
missing=()
for tool in git curl zstd uv npm cargo cc pkg-config dpkg-deb readelf strip rsync; do
  command -v "$tool" > /dev/null || missing+=("$tool")
done
[ ${#missing[@]} = 0 ] || die "Needed to build the app, not found: ${missing[*]} (see ./scripts/ubuntu-app.sh --help)."
pkg-config --exists webkit2gtk-4.1 || die "WebKitGTK's headers are needed: sudo apt install libwebkit2gtk-4.1-dev"

# The versions the Mac app ships, from its scripts, so that both apps are built from the same sources.
eval "$(grep -E '^(LIBDE265|LIBHEIF|LLAMA)=\(.*\)$|^(CMAKE|NINJA)_VERSION=[0-9.]+$' "$ROOT/scripts/macos-native.sh")"
eval "$(sed -n '/^DE265_OPTS=(/,/)$/p; /^HEIF_OPTS=(/,/)$/p' "$ROOT/scripts/macos-native.sh")"
eval "$(grep -E '^PY_(RELEASE|VERSION)=[0-9.]+$' "$ROOT/scripts/macos-app.sh")"
: "${LIBDE265[2]}" "${LIBHEIF[2]}" "${LLAMA[2]}" "${DE265_OPTS[0]}" "${HEIF_OPTS[0]}" "$CMAKE_VERSION" "$NINJA_VERSION"
# SHA256 of that Python for Linux, from the release's SHA256SUMS: a new PY_VERSION or PY_RELEASE needs new ones here.
PY_INSTALL=(install_only_stripped.tar.gz bbe27549e475fe5f22d42a8e0d553dc79d80d8a00e05712599637857d287360e)
PY_FULL=(pgo+lto-full.tar.zst ddf4987ee4d187eff15f79358c032cfa69f41fa2c1153cba801d0b9e2c5da4f9)
ZIG_VERSION=0.17.1
GLIBC=2.35  # the oldest glibc the C++ parts run on: Ubuntu 22.04's

FALLBACK="${SHOGAI_LOCAL_LLM_FALLBACK:-}"
[[ -z "$FALLBACK" || "$FALLBACK" =~ ^https?://[A-Za-z0-9.:-]+(/[A-Za-z0-9./_-]*)?$ ]] \
  || die "SHOGAI_LOCAL_LLM_FALLBACK must be an address like http://192.168.1.20:8097, not '$FALLBACK'."
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
PREFIX=/opt/shogai  # where the package puts the app
PKG="$OUT/package"  # the package's files, as they will be installed
APP="$PKG$PREFIX"
DEB="$OUT/shogai_${VERSION}_amd64.deb"
PY_CACHE="$ROOT/build/python"
CARGO_REGISTRY="${CARGO_HOME:-$HOME/.cargo}"
# One compiler per processor, but no more than fit in the free memory: each takes up to about 400 MB.
JOBS="$(awk -v cpus="$(nproc)" '/^MemAvailable/ { n = int($2 / 400000); print (n < 1 ? 1 : (n > cpus ? cpus : n)) }' /proc/meminfo)"
export npm_config_update_notifier=false

# --------------------------------------------------------------------------------------------- the native programs

# done_already NAME STAMP: was NAME built with exactly this STAMP (pins and options)?
done_already() { [ -f "$NATIVE/.stamp-$1" ] && [ "$(cat "$NATIVE/.stamp-$1")" = "$2" ]; }
mark_done() { echo "$2" > "$NATIVE/.stamp-$1"; }

# quietly LOG COMMAND...: run it with its output in a log, shown only if it fails.
quietly() {
  local log="$NATIVE/$1.log"
  shift
  "$@" > "$log" 2>&1 || { tail -40 "$log" >&2; die "Failed: $* (log: $log)"; }
}

# fetch NAME TAG COMMIT URL: a shallow clone of the tag, checked against the pinned commit.
fetch() {
  local dir="$NATIVE/src/$1"
  [ -d "$dir" ] && [ "$(git -C "$dir" rev-parse HEAD 2> /dev/null)" = "$3" ] && return 0
  rm -rf "$dir"
  echo "Fetching $1 $2 ..."
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$2" "$4" "$dir"
  [ "$(git -C "$dir" rev-parse HEAD)" = "$3" ] || die "$1 $2 is not commit $3 any more: check the tag before updating the pin."
}

# cxx_build NAME CPU TARGET CMAKE_OPTION...: configure and build $NATIVE/src/NAME for that kind of processor.
cxx_build() {
  local name="$1" cpu="$2" target="$3"
  shift 3
  rm -rf "$NATIVE/build-$name"
  SHOGAI_ZIG_CPU="$cpu" quietly "$name-cmake" cmake -S "$NATIVE/src/$name" -B "$NATIVE/build-$name" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER="$NATIVE/tools/zig-cc" -DCMAKE_CXX_COMPILER="$NATIVE/tools/zig-c++" \
    -DCMAKE_AR="$NATIVE/tools/zig-ar" -DCMAKE_RANLIB="$NATIVE/tools/zig-ranlib" \
    -DCMAKE_INSTALL_PREFIX="$NATIVE/prefix" -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_PREFIX_PATH="$NATIVE/prefix" \
    -DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF -DCMAKE_INSTALL_RPATH='$ORIGIN' "$@"
  SHOGAI_ZIG_CPU="$cpu" quietly "$name-build" cmake --build "$NATIVE/build-$name" --target "$target" -j "$JOBS"
}

# cargo_build DIR TARGET_DIR [RUSTC_FLAG...]: a release build whose binary does not name this computer's folders.
cargo_build() {
  local dir="$1" target="$2" flags="" flag
  shift 2
  for flag in "$@" "--remap-path-prefix=$CARGO_REGISTRY=/cargo" "--remap-path-prefix=$ROOT=/shogai"; do
    flags+="${flags:+$'\x1f'}$flag"  # not RUSTFLAGS, which splits a folder's name at its spaces
  done
  CARGO_ENCODED_RUSTFLAGS="$flags" CARGO_TARGET_DIR="$NATIVE/$target" \
    quietly "$target" cargo build --release --locked --manifest-path "$dir/Cargo.toml"
}

native() {
  local stamp zig tools="$NATIVE/tools"
  mkdir -p "$NATIVE/src" "$NATIVE/prefix"

  # Build tools from PyPI, pinned, in an environment of their own; Zig is the C++ compiler.
  stamp="cmake $CMAKE_VERSION ninja $NINJA_VERSION zig $ZIG_VERSION glibc $GLIBC in $NATIVE"
  if ! done_already tools "$stamp"; then
    echo "Fetching the build tools (CMake, Ninja, Zig) ..."
    rm -rf "$tools"
    uv venv --quiet "$tools"
    uv pip install --quiet --python "$tools/bin/python" "cmake==$CMAKE_VERSION" "ninja==$NINJA_VERSION" \
      "ziglang==$ZIG_VERSION"
    zig="$(find "$tools/lib" -path '*/ziglang/zig' -type f | head -1)"
    [ -x "$zig" ] || die "The ziglang package has no zig program."
    local name
    for name in cc c++ ar ranlib; do
      # The file prefix map: source paths compiled into messages start at /shogai-native, not at this folder.
      case "$name" in
        cc | c++) printf '#!/bin/sh\nexec "%s" %s -target x86_64-linux-gnu.%s -mcpu="${SHOGAI_ZIG_CPU:-x86_64}" "-ffile-prefix-map=%s=/shogai-native" "$@"\n' \
          "$zig" "$name" "$GLIBC" "$NATIVE" ;;
        *) printf '#!/bin/sh\nexec "%s" %s "$@"\n' "$zig" "$name" ;;
      esac > "$tools/zig-$name"
      chmod +x "$tools/zig-$name"
    done
    mark_done tools "$stamp"
  fi
  export ZIG_GLOBAL_CACHE_DIR="$NATIVE/zig-cache" ZIG_LOCAL_CACHE_DIR="$NATIVE/zig-cache"
  local PATH="$tools/bin:$PATH"

  # libde265 (LGPL-3.0, HEVC decoder) and libheif (LGPL-3.0, HEIF container), shared; decoding only, as in the Mac app.
  stamp="${LIBDE265[*]} ${DE265_OPTS[*]} $(cat "$NATIVE/.stamp-tools")"
  if ! done_already libde265 "$stamp"; then
    fetch "${LIBDE265[@]}"
    echo "Building libde265 ..."
    cxx_build libde265 x86_64 install "${DE265_OPTS[@]}"
    mark_done libde265 "$stamp"
  fi
  stamp="${LIBHEIF[*]} ${HEIF_OPTS[*]} $(cat "$NATIVE/.stamp-libde265")"
  if ! done_already libheif "$stamp"; then
    fetch "${LIBHEIF[@]}"
    echo "Building libheif ..."
    PKG_CONFIG_LIBDIR="$NATIVE/prefix/lib/pkgconfig" cxx_build libheif x86_64 install "${HEIF_OPTS[@]}"
    mark_done libheif "$stamp"
  fi

  # heic2png (MIT), against the libheif above, which it finds in the app's lib/.
  stamp="$(cat "$ROOT/heic2png/Cargo.lock" "$ROOT/heic2png/Cargo.toml" "$ROOT"/heic2png/src/*.rs | sha256sum) $(cat "$NATIVE/.stamp-libheif")"
  if ! done_already heic2png "$stamp"; then
    echo "Building heic2png ..."
    SYSTEM_DEPS_LIBHEIF_NO_PKG_CONFIG=1 SYSTEM_DEPS_LIBHEIF_LIB=heif \
      SYSTEM_DEPS_LIBHEIF_SEARCH_NATIVE="$NATIVE/prefix/lib" SYSTEM_DEPS_LIBHEIF_INCLUDE="$NATIVE/prefix/include" \
      cargo_build "$ROOT/heic2png" build-heic2png -C 'link-arg=-Wl,-rpath,$ORIGIN/../lib' \
      -C "link-arg=-Wl,-rpath-link,$NATIVE/prefix/lib"
    mark_done heic2png "$stamp"
  fi

  # The app's window (desktop/, MIT), Tauri with the system's WebKitGTK.
  stamp="$(cat "$ROOT/desktop/Cargo.lock" "$ROOT/desktop/Cargo.toml" "$ROOT/desktop/build.rs" "$ROOT/desktop/tauri.conf.json" \
    "$ROOT"/desktop/src/*.rs "$ROOT"/desktop/splash/* "$ROOT"/desktop/icons/* | sha256sum) $(pkg-config --modversion webkit2gtk-4.1)"
  if ! done_already desktop "$stamp"; then
    echo "Building the app's window (Tauri; a few minutes the first time) ..."
    cargo_build "$ROOT/desktop" build-desktop
    mark_done desktop "$stamp"
  fi

  # llama-server (MIT), one program without a graphics card's help. x86_64_v3: AVX2 and FMA, in PCs since about 2013.
  local opts=(-DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_BMI2=ON -DGGML_FMA=ON
    -DGGML_F16C=ON -DGGML_OPENMP=OFF -DGGML_BLAS=OFF -DGGML_CCACHE=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_UI=OFF
    -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_CONNECT=OFF -DLLAMA_LLGUIDANCE=OFF -DLLAMA_BUILD_TESTS=OFF
    -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_APP=OFF
    -DLLAMA_BUILD_IS_DEV=OFF -DLLAMA_BUILD_NUMBER="${LLAMA[1]#b}"  # the shallow clone cannot count its commits
    -DCMAKE_SKIP_RPATH=ON)  # CMake's empty placeholder would have it look for libraries in the current folder
  stamp="${LLAMA[*]} x86_64_v3 ${opts[*]} $(cat "$NATIVE/.stamp-tools")"
  if ! done_already llama-server "$stamp"; then
    fetch "${LLAMA[@]}"
    echo "Building llama-server (a few minutes) ..."
    cxx_build llama.cpp x86_64_v3 llama-server "${opts[@]}"
    if grep -n "DOWNLOAD\|Downloading" "$NATIVE/llama.cpp-cmake.log"; then die "llama.cpp's configure step downloaded something."; fi
    mark_done llama-server "$stamp"
  fi
}

# ------------------------------------------------------------------------------------------------------ the package

# fetch_python VARIANT SHA256: prints the path of that python-build-standalone archive in build/python, downloaded
# once (resumed if cut) and checked against its SHA256 each time; a wrong file is deleted.
fetch_python() {
  local name="cpython-$PY_VERSION+$PY_RELEASE-x86_64-unknown-linux-gnu-$1" path
  path="$PY_CACHE/$name"
  if [ ! -f "$path" ]; then
    mkdir -p "$PY_CACHE"
    echo "Downloading $name ..." >&2
    curl -fL --silent --show-error --retry 3 -C - -o "$path.part" \
      "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_RELEASE/${name//+/%2B}" >&2 \
      || die "Downloading $name failed; run again to resume."
    mv "$path.part" "$path"
  fi
  if [ "$(sha256sum "$path" | cut -d' ' -f1)" != "$2" ]; then
    rm -f "$path"
    die "$name has the wrong SHA256 and was deleted; run again."
  fi
  echo "$path"
}

# elf_files: every program and library in the package.
elf_files() {
  find "$PKG" -type f \( -name '*.so' -o -name '*.so.*' -o -perm -u+x \) -print0 | while IFS= read -r -d '' file; do
    [ "$(head -c 4 "$file" | tail -c 3)" != ELF ] || printf '%s\0' "$file"
  done
}

build() {
  echo "Building $DEB (Shōgai $VERSION, Python $PY_VERSION, x86_64)"
  native
  rm -rf "$PKG" "$DEB" "$DEB.sha256"
  mkdir -p "$APP/app/backend" "$APP/app/frontend" "$APP/app/scripts" "$APP/app/bin" "$APP/app/lib" "$APP/licenses"

  # --- Python: the pinned relocatable CPython, without what the app does not use.
  local py="$APP/python/bin/python3" minor stdlib archive
  archive="$(fetch_python "${PY_INSTALL[@]}")"
  tar -xzf "$archive" -C "$APP"  # its one folder is python/
  [ "$("$py" -I -c 'import platform; print(platform.python_version())')" = "$PY_VERSION" ] \
    || die "The Python archive is not $PY_VERSION."
  minor="${PY_VERSION%.*}"
  stdlib="$APP/python/lib/python$minor"
  rm -rf "$stdlib/test" "$stdlib/idlelib" "$stdlib/tkinter" "$stdlib/turtledemo" "$stdlib/ensurepip" \
    "$stdlib/lib-dynload"/_tkinter.* "$APP/python/lib"/libtcl* "$APP/python/lib"/libtk* "$APP/python/lib/pkgconfig" \
    "$APP/python/lib"/{tcl,tk,itcl,thread}* "$APP/python/share" "$APP/python/include"
  # Its python3 has the interpreter linked in; the shared copy goes unless something needs it.
  if ! readelf -d "$APP/python/bin/python$minor" | grep -q 'NEEDED.*libpython'; then
    rm -f "$APP/python/lib"/libpython*
  fi

  # --- Dependencies: exactly backend/uv.lock, wheels only.
  uv export --quiet --project "$ROOT/backend" --frozen --no-dev --no-emit-project --no-hashes -o "$OUT/requirements.txt"
  uv pip install --quiet --python "$py" --break-system-packages --only-binary :all: -r "$OUT/requirements.txt"
  # The app installs nothing and starts no console scripts (their #! lines name this folder).
  rm -rf "$stdlib/EXTERNALLY-MANAGED" "$stdlib/site-packages/pip" "$stdlib/site-packages"/pip-*.dist-info
  find "$APP/python/bin" -mindepth 1 ! -name 'python*' -exec rm -f {} +
  rm -f "$APP/python/bin"/python*-config

  # --- The app: the repository's layout, so PROJECT_DIR-relative paths in config.py work unchanged.
  rsync -a --exclude __pycache__ --exclude '*.pyc' "$ROOT/backend/shogai" "$APP/app/backend/"
  cp "$ROOT/VERSION" "$APP/app/VERSION"
  cp "$ROOT/scripts/local-llm.sh" "$APP/app/scripts/"
  cp "$ROOT/desktop/ubuntu/install-update" "$APP/"  # its own updates: run by pkexec, which asks as the policy below says
  [ -d "$ROOT/frontend/node_modules" ] || npm --prefix "$ROOT/frontend" ci --no-audit --no-fund > /dev/null
  # Into the package, not frontend/dist, which a Shōgai run from source may be serving right now.
  (cd "$ROOT/frontend" && npx --no-install tsc --noEmit && npx --no-install vite build --logLevel error \
    --outDir "$APP/app/frontend/dist" --emptyOutDir) || die "The UI did not build."
  echo "../../../../app/backend" > "$stdlib/site-packages/shogai-app.pth"  # from site-packages to /opt/shogai/app/backend
  cp "$NATIVE/build-heic2png/release/heic2png" "$NATIVE/build-llama.cpp/bin/llama-server" "$APP/app/bin/"
  local lib
  for lib in libheif libde265; do  # under the names they are linked by, not the full version's
    cp -L "$NATIVE/prefix/lib/$lib.so" "$APP/app/lib/$(readelf -d "$NATIVE/prefix/lib/$lib.so" | sed -n 's/.*(SONAME).*\[\(.*\)\]/\1/p')"
  done
  # Without Zig's debug information, which is most of their size and names this computer's folders.
  strip --strip-unneeded "$APP/app/bin/llama-server" "$APP/app/lib"/*
  cp "$NATIVE/build-desktop/release/Shogai" "$APP/shogai"

  # --- The build, as the sidebar shows it ("-dirty": something it was built from is not committed).
  local commit
  commit="$(git -C "$ROOT" rev-parse --short HEAD 2> /dev/null || echo unknown)"
  [ -z "$(git -C "$ROOT" status --porcelain -- backend frontend desktop heic2png scripts VERSION 2> /dev/null)" ] || commit="$commit-dirty"
  printf 'SHOGAI_COMMIT=%s\nSHOGAI_BUILD_DATE=%s\n' "$commit" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$APP/app/build-info.env"
  [ -z "$FALLBACK" ] || echo "SHOGAI_LOCAL_LLM_FALLBACK=$FALLBACK" >> "$APP/app/build-info.env"

  # --- Licences of everything in it. No GPL code may ship (pillow-heif's x265 is why the app reads HEIC with pi-heif).
  local full="$OUT/python-full"
  archive="$(fetch_python "${PY_FULL[@]}")"
  rm -rf "$full" && mkdir -p "$full"
  zstd -dcq "$archive" | tar -xf - -C "$full" python/licenses python/PYTHON.json
  "$py" -I -B "$ROOT/scripts/ubuntu-licences.py" --app "$APP" --python-full "$full/python" --native "$NATIVE/src" \
    --source "libde265 ${LIBDE265[1]} ${LIBDE265[2]} ${LIBDE265[3]}" --source "libheif ${LIBHEIF[1]} ${LIBHEIF[2]} ${LIBHEIF[3]}" \
    --source "llama.cpp ${LLAMA[1]} ${LLAMA[2]} ${LLAMA[3]}" --crate "$ROOT/desktop" --crate "$ROOT/heic2png" \
    || die "The licences are not complete."
  rm -rf "$full"
  [ -z "$(find "$PKG" -iname '*x265*' -print -quit)" ] || die "An x265 (GPL) library is in the app."

  # --- Bytecode, compiled now: the app cannot write to /opt. The paths in it are those of the installed app.
  find "$APP" -name __pycache__ -type d -prune -exec rm -rf {} +
  "$py" -I -B -m compileall -f -q -j 0 --invalidation-mode unchecked-hash -s "$APP" -p "$PREFIX" \
    "$APP/python/lib" "$APP/app/backend" > /dev/null

  # --- The desktop's side: a command, the menu entry (its name is the window's app id, desktop/src/gtk.rs), icons.
  mkdir -p "$PKG/usr/bin" "$PKG/usr/share/applications" "$PKG/usr/share/doc/shogai" "$PKG/DEBIAN"
  ln -s "$PREFIX/shogai" "$PKG/usr/bin/shogai"
  mkdir -p "$PKG/usr/share/polkit-1/actions"
  cp "$ROOT/desktop/ubuntu/app.shogai.Shogai.policy" "$PKG/usr/share/polkit-1/actions/"
  cat > "$PKG/usr/share/applications/app.shogai.Shogai.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Shōgai
GenericName=Personal relation advisor
Comment=Notes about the people in your circle, and advice drawn from them
Comment[vi]=Ghi chú về những người quanh bạn, và lời khuyên từ các ghi chú đó
Exec=/opt/shogai/shogai
Icon=app.shogai.Shogai
Terminal=false
Categories=Office;ContactManagement;
Keywords=people;notes;contacts;Shogai;
StartupNotify=true
StartupWMClass=app.shogai.Shogai
DESKTOP
  "$py" -I -B - "$ROOT/desktop/icons/icon.png" "$PKG/usr/share/icons/hicolor" <<'ICONS'
import sys
from pathlib import Path
from PIL import Image

with Image.open(sys.argv[1]) as icon:
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        folder = Path(sys.argv[2]) / f"{size}x{size}" / "apps"
        folder.mkdir(parents=True)
        icon.resize((size, size), Image.Resampling.LANCZOS).save(folder / "app.shogai.Shogai.png")
ICONS
  { echo "Shōgai: https://github.com/hoangtrungnguyen/shogai"
    echo "The licences of the programs and packages in it are in $PREFIX/licenses."
    echo
    cat "$ROOT/LICENSE"; } > "$PKG/usr/share/doc/shogai/copyright"

  # --- Nothing in it may name this computer's folders, or need a library that is neither in it nor in its Depends.
  local bad
  bad="$(grep -rlF -e "$HOME/" -e "$ROOT" "$PKG" || true)"
  [ -z "$bad" ] || die "Files in the package name this computer's folders:"$'\n'"$bad"
  # A wheel's libraries can lack a path to each other: its Python module, which has one, loads them all.
  bad="$(elf_files | xargs -0 -n 1 ldd 2> /dev/null | sed -n 's/^[[:space:]]*\([^ ]*\) => not found.*/\1/p' | sort -u \
    | while read -r lib; do [ -n "$(find "$APP" -name "$lib" -print -quit)" ] || echo "$lib"; done)"
  [ -z "$bad" ] || die "Libraries the app needs are missing:"$'\n'"$bad"
  bad="$(elf_files | xargs -0 readelf -d 2> /dev/null | sed -n 's/.*(R\(UN\)\{0,1\}PATH).*\[\(.*\)\]/\2/p' | tr ':' '\n' \
    | grep -v '^\$ORIGIN' | sort -u || true)"
  [ -z "$bad" ] && ! elf_files | xargs -0 readelf -d 2> /dev/null | grep -q 'PATH).*\[\(\|:.*\|.*:\|.*::.*\)\]' \
    || die "Programs in the package look for libraries outside it: ${bad:-in the current folder}"
  local glibc
  glibc="$(elf_files | xargs -0 readelf -W --version-info 2> /dev/null | grep -oE 'Name: GLIBC_[0-9.]+ +Flags: [a-z]+' \
    | grep -v WEAK | grep -oE '[0-9]+\.[0-9]+' | sort -uV | tail -1)"
  [ -n "$glibc" ] || die "Could not tell which glibc the app needs."

  # --- The package. Only voice memos need gstreamer1.0-plugins-bad, which brings some 50 packages: apt installs it
  # unless told --no-install-recommends.
  chmod -R u=rwX,go=rX "$PKG"
  cat > "$PKG/DEBIAN/control" <<CONTROL
Package: shogai
Version: ${VERSION/-/\~}
Architecture: amd64
Maintainer: hoangtrungnguyen <https://github.com/hoangtrungnguyen/shogai>
Homepage: https://github.com/hoangtrungnguyen/shogai
Section: misc
Priority: optional
Installed-Size: $(du -sk --apparent-size --exclude=DEBIAN "$PKG" | cut -f1)
Depends: libc6 (>= $glibc), libgcc-s1, libwebkit2gtk-4.1-0 (>= 2.40), libgtk-3-0t64 (>= 3.24) | libgtk-3-0 (>= 3.24), libsecret-tools, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, ca-certificates, curl, lsof, pkexec | policykit-1, procps, xdg-utils
Recommends: gnome-keyring | kwalletmanager, gstreamer1.0-plugins-bad, gstreamer1.0-libav
Description: Personal relation advisor
 Shōgai keeps what you know about the people in your circle as Markdown notes
 on this computer, turns new notes and photos into one profile per person, and
 answers questions about them, with Gemini or with a small local AI model.
CONTROL
  (cd "$PKG" && find opt usr -type f -print0 | sort -z | xargs -0 md5sum) > "$PKG/DEBIAN/md5sums"
  chmod 644 "$PKG/DEBIAN/control" "$PKG/DEBIAN/md5sums"
  dpkg-deb --root-owner-group -Zxz --threads-max="$JOBS" --build "$PKG" "$DEB" > /dev/null
  (cd "$OUT" && sha256sum "$(basename "$DEB")") > "$DEB.sha256"
  echo "Built $DEB ($(du -h "$DEB" | cut -f1); installed $(du -sh "$APP" | cut -f1); needs glibc $glibc)"
  echo "Install it: sudo apt install '$DEB'"
}

# -------------------------------------------------------------------------------------------------------- the checks

tmp="" app="" app_pid="" screen_pid="" feedback_pid="" share_pid="" clean=()
# not_checked WHAT: a check this computer cannot run: a note, or with SHOGAI_CHECK_ALL=1 the end of the run.
not_checked() {
  [ "${SHOGAI_CHECK_ALL:-}" != 1 ] || die "Not checked, and SHOGAI_CHECK_ALL=1 needs every check: $*"
  echo "Not checked: $*"
}
free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
app_log() { cat "$tmp/home/.local/state/shogai/shogai.log" 2> /dev/null || true; }
listening() { lsof -nP -t -iTCP:"$1" -sTCP:LISTEN 2> /dev/null | head -1; }
listens_on() { lsof -nP -a -p "$1" -iTCP -sTCP:LISTEN -Fn 2> /dev/null | sed -n 's/^n//p' | sort -u | tr '\n' ' '; }
gone() { ! kill -0 "$1" 2> /dev/null; }
answers() { curl -fsS "$1" -o /dev/null 2> /dev/null; }
mode_of() { stat -c %a "$1"; }
# wait_until SECONDS WHAT COMMAND...: poll COMMAND every 0.2 s.
wait_until() {
  local limit="$1" what="$2" start=$SECONDS
  shift 2
  until "$@"; do
    [ $((SECONDS - start)) -lt "$limit" ] || { app_log | tail -30 >&2; die "Timed out after $limit s: $what"; }
    sleep 0.2
  done
}

# launch_app [VAR=value ...]: start the app on a free port (sets app_pid, port, base). Its setup screen would download
# the local model: from a mirror where nothing listens (`clean`). Nor does it look for updates on GitHub:
# scripts/ubuntu-rehearsal.sh has a stand-in.
launch_app() {
  port="$(free_port)"
  base="http://127.0.0.1:$port"
  "${clean[@]}" SHOGAI_PORT="$port" "$@" "$app/shogai" > "$tmp/app-output.log" 2>&1 &
  app_pid=$!
}

# start_app [VAR=value ...]: launch_app, then wait until it serves.
start_app() {
  launch_app "$@"
  local start=$SECONDS
  until answers "$base/api/health"; do
    kill -0 "$app_pid" 2> /dev/null || { app_log >&2; cat "$tmp/app-output.log" >&2; die "The app exited."; }
    [ $((SECONDS - start)) -lt 60 ] || { app_log >&2; die "The app's server did not answer in 60 s."; }
    sleep 0.2
  done
}

quit_app() {
  kill -TERM "$app_pid"
  wait_until 30 "the app quits" gone "$app_pid"
  app_pid=""
}

check() {
  local tool server health route start listens
  for tool in Xvfb lsof python3; do
    command -v "$tool" > /dev/null || die "$tool is needed for the check (sudo apt install xvfb lsof python3)."
  done
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/shogai-check.XXXXXX")"
  trap 'set +e  # clean up whatever is there
    [ -z "$app_pid" ] || kill -9 "$app_pid" 2> /dev/null
    [ -z "$feedback_pid" ] || kill "$feedback_pid" 2> /dev/null
    [ -z "$share_pid" ] || kill "$share_pid" 2> /dev/null
    [ -z "$screen_pid" ] || kill "$screen_pid" 2> /dev/null
    sleep 2; chmod -R u+w "$tmp"; rm -rf "$tmp"' EXIT
  mkdir -p "$tmp/home" "$tmp/data" "$tmp/run"
  chmod 700 "$tmp/run"

  # The package: what apt makes of it, who owns its files, the menu entry.
  dpkg-deb --info "$DEB" > /dev/null || die "$DEB is not a package."
  [ -z "$(dpkg-deb --contents "$DEB" | awk '$2 != "root/root"' | head -1)" ] || die "Files in the package do not belong to root."
  if command -v apt-get > /dev/null; then
    apt-get install --simulate "$DEB" > "$tmp/apt.log" 2>&1 || { cat "$tmp/apt.log" >&2; die "apt would not install it."; }
    echo "Package: apt can install it here, with $(grep '^Inst ' "$tmp/apt.log" | grep -vc '^Inst shogai ' || true) other packages."
  fi
  ! command -v desktop-file-validate > /dev/null || desktop-file-validate "$PKG/usr/share/applications/app.shogai.Shogai.desktop" \
    || die "The menu entry is not valid."

  # From here on the app runs from another folder than it was built in, read-only, as in /opt.
  dpkg-deb -x "$DEB" "$tmp/package"
  app="$tmp/package$PREFIX"
  chmod -R a-w "$tmp/package"
  touch "$tmp/before"
  Xvfb -displayfd 3 -screen 0 1400x950x24 -nolisten tcp 3> "$tmp/display" 2> /dev/null &
  screen_pid=$!
  wait_until 10 "the check's own screen" test -s "$tmp/display"
  # "${clean[@]}" [VAR=value ...] COMMAND...: as a new user of this computer would run it, on that screen.
  clean=(env -i -C "$tmp/home" HOME="$tmp/home" PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR="$tmp" DISPLAY=":$(cat "$tmp/display")"
    GDK_BACKEND=x11 XDG_RUNTIME_DIR="$tmp/run" SHOGAI_RELAY_POLL=0 SHOGAI_LOCAL_LLM_MIRROR=http://127.0.0.1:9 SHOGAI_UPDATE_URL=off)

  local models="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}" lport="" with_model=()
  if [ -f "$models/Qwen3.5-0.8B-Q4_K_M.gguf" ] && [ -f "$models/Qwen3.5-0.8B-mmproj-F16.gguf" ]; then
    lport="$(free_port)"
    with_model=(SHOGAI_PROVIDER_TEXT=local SHOGAI_LOCAL_LLM_URL="http://127.0.0.1:$lport/v1" SHOGAI_MODELS_DIR="$models")
  fi
  # A stand-in for the feedback service, which writes down every request: nobody has allowed any yet.
  local fport
  fport="$(free_port)"
  mkdir "$tmp/feedback"
  python3 -m http.server "$fport" --bind 127.0.0.1 --directory "$tmp/feedback" 2> "$tmp/feedback.log" &
  feedback_pid=$!

  start=$SECONDS
  start_app SHOGAI_DATA_DIR="$tmp/data" SHOGAI_FEEDBACK_URL="http://127.0.0.1:$fport" "${with_model[@]}"
  health="$(curl -fsS "$base/api/health")"
  echo "Server answered within $((SECONDS - start + 1)) s of launch: ${health:0:100}…"
  server="$(listening "$port")"
  [ "$(ps -o ppid= -p "$server" | tr -d ' ')" = "$app_pid" ] || die "The server on $port was not started by the app."
  wait_until 30 "the window loads the UI" grep -q "UI loaded from $base/" "$tmp/home/.local/state/shogai/shogai.log"
  echo "The window loads the UI."
  # Also with a data folder elsewhere, as here: what WebKit keeps, such as saved chats, stays in the app's own.
  local own="$tmp/home/.local/share/shogai"
  [ "$(mode_of "$own")$(mode_of "$own/webview")" = 700700 ] || die "The folder with the UI's saved chats is readable by others."

  listens="$(listens_on "$server")"
  [ "$listens" = "127.0.0.1:$port " ] || die "The server listens on: $listens (want only 127.0.0.1:$port)"
  [ -z "$(listens_on "$app_pid")" ] || die "The app itself listens on a port."
  [[ "$health" == *'"public_profile":false'* ]] || die "The app has the public profile on."
  for route in api/me api/public llms.txt ask.html api/update; do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$base/$route")" = 404 ] || die "The app serves /$route."
  done
  echo "Listens on 127.0.0.1:$port only; the public page is off."

  local outside pid
  for pid in "$app_pid" "$server"; do
    outside="$(lsof -nP -p "$pid" -Fn 2> /dev/null | sed -n 's/^n//p' | grep -F -e "$HOME/" -e "$ROOT/" -e /usr/local/ \
      | grep -vF "$models" || true)"
    [ -z "$outside" ] || die "Process $pid opened files outside the app and the system:"$'\n'"$outside"
  done
  echo "Opened no file from this user's folders or the repository."

  "${clean[@]}" SHOGAI_DATA_DIR="$tmp/data" timeout 20 "$app/shogai" > "$tmp/second.log" 2>&1 || die "A second start failed: $(cat "$tmp/second.log")"
  grep -q "already open" "$tmp/second.log" && ! gone "$app_pid" || die "A second start did not find the first one."
  echo "Opening it again shows the window that is open."

  local llama=""
  if [ -n "$lport" ]; then
    wait_until 90 "the local model answers on $lport" answers "http://127.0.0.1:$lport/health"
    llama="$(listening "$lport")"
    [ "$(readlink "/proc/$llama/exe")" = "$app/app/bin/llama-server" ] || die "The app started $(readlink "/proc/$llama/exe"), not its own llama-server."
    listens="$(listens_on "$llama")"
    [ "$listens" = "127.0.0.1:$lport " ] || die "llama-server listens on: $listens"
    curl -fsS "http://127.0.0.1:$lport/v1/chat/completions" -H 'Content-Type: application/json' \
      -d '{"messages":[{"role":"user","content":"Reply with the single word: ready"}],"max_tokens":8,"temperature":0}' \
      | grep -q '"content"' || die "llama-server gave no answer."
    echo "Local model: the app started its own llama-server on 127.0.0.1:$lport; it answers."
  else
    not_checked "the local model (it is not downloaded in $models; ./scripts/local-llm.sh download)"
  fi

  start=$SECONDS
  quit_app
  gone "$server" || die "The server is still running after the app quit."
  [ -z "$llama" ] || gone "$llama" || die "llama-server is still running after the app quit."
  [ -z "$(find "$tmp/run" -name 'shogai-*.sock')" ] || die "The app left its socket behind."
  app_log | grep -q "Server stopped after" || { app_log | tail -20 >&2; die "The app did not stop its server cleanly."; }
  echo "Quit within $((SECONDS - start + 1)) s: server$([ -z "$llama" ] || echo " and local model") stopped, nothing left running."
  kill "$feedback_pid" 2> /dev/null && wait "$feedback_pid" 2> /dev/null || true
  feedback_pid=""
  [ ! -s "$tmp/feedback.log" ] || die "The app sent to the feedback service without consent: $(cat "$tmp/feedback.log")"
  echo "Feedback: nothing was sent, as nobody allowed it."

  check_data
  check_folder
  check_download "$models"
  check_heic
  check_keyring
  [ -z "$(find "$tmp/package" -newer "$tmp/before" -print -quit)" ] || die "Something was written into the app."
  local said status=0
  said="$("$ROOT/scripts/ubuntu-rehearsal.sh" "$DEB" 2>&1)" || status=$?
  case "$status" in
    0) echo "$said" ;;
    3) not_checked "installing and updating it on a clean Ubuntu ($said)" ;;
    *) echo "$said" >&2; die "The rehearsal on a clean Ubuntu failed." ;;
  esac
  echo "Check passed."
}

# The default data folder: readable only by the user, locked while the server runs; an import backs it up and copies
# another one in exactly; a killed app takes its server with it.
check_data() {
  local own="$tmp/home/.local/share/shogai" server dir report archive
  local import=("${clean[@]}" SHOGAI_DESKTOP=1 SHOGAI_DATA_DIR="$own/data" SHOGAI_BACKUP_PATH="$own/backups"
    "$app/python/bin/python3" -I -B -u -m shogai import "$tmp/src")
  start_app
  curl -fsS "$base/api/health" | grep -qF "\"data_dir\":\"$own/data\"" || die "The server does not use $own/data."
  for dir in "$own" "$own/data"; do
    [ "$(mode_of "$dir")" = 700 ] || die "$dir is readable by others ($(mode_of "$dir"))."
  done
  echo "Data folder: ~/.local/share/shogai/data, readable only by you."
  mkdir -p "$tmp/src/data/people/an/sources" "$tmp/src/data/people/bao" "$tmp/src/data/settings"
  echo "# An" > "$tmp/src/data/people/an/profile.md"
  echo "a note" > "$tmp/src/data/people/an/sources/note.md"
  printf '# B\xe1\xba\xa3o Y\xe1\xba\xbfn\n' > "$tmp/src/data/people/bao/profile.md"
  head -c 2000000 /dev/urandom > "$tmp/src/data/people/bao/photo.jpg"
  "${import[@]}" > "$tmp/import.log" 2>&1 && die "An import ran while the server was using the data folder."
  grep -q "Another Shōgai is using" "$tmp/import.log" || { cat "$tmp/import.log" >&2; die "Wrong refusal."; }

  server="$(listening "$port")"
  { kill -9 "$app_pid" && wait "$app_pid"; } 2> /dev/null || true
  app_pid=""
  wait_until 10 "the server stops after the app was killed" gone "$server"
  echo "Killed with -9: the server stopped by itself."

  mkdir -p "$own/data/people/old-friend"
  echo "# Old friend" > "$own/data/people/old-friend/profile.md"
  report="$("${import[@]}")" || die "The import failed: $report"
  case "$report" in "Imported 2 people"*) ;; *) die "Unexpected import report: $report" ;; esac
  archive="$(find "$own/backups" -name '*-before-import.tar.gz')"
  [ -n "$archive" ] && [ "$(mode_of "$archive")" = 600 ] || die "No private backup in $own/backups."
  tar -xOzf "$archive" ./people/old-friend/profile.md | grep -q "Old friend" || die "The backup lacks the old data."
  diff -r -x .shogai.lock "$tmp/src/data" "$own/data" > /dev/null || die "The imported data differs from its source."
  start_app
  curl -fsS "$base/api/health" | grep -q '"people":2' || die "The app does not show the 2 imported people."
  quit_app
  echo "Import: refused while the server runs; then the old data is backed up and the copy is exact."
}

# File > Change Data Folder…, without its dialogs: the data (the 2 people check_data left) is copied to another folder,
# the app uses the folder named in data-folder.txt, and when that folder is gone the app says so instead of starting an
# empty database there or going back to the old one.
check_folder() {
  local own="$tmp/home/.local/share/shogai" chosen="$tmp/home/Other disk/Shogai" log="$tmp/home/.local/state/shogai/shogai.log" report
  report="$("${clean[@]}" SHOGAI_DESKTOP=1 SHOGAI_DATA_DIR="$own/data" "$app/python/bin/python3" -I -B -u -m shogai copy "$chosen")" \
    || die "The copy failed: $report"
  case "$report" in "Copied 2 people"*) ;; *) die "Unexpected copy report: $report" ;; esac
  diff -r -x .cache -x .tmp -x .shogai.lock "$own/data" "$chosen" > /dev/null || die "The copied data differs from its source."
  [ "$(mode_of "$chosen")" = 700 ] || die "The copied folder is readable by others."
  echo "$chosen" > "$own/data-folder.txt"
  start_app
  curl -fsS "$base/api/health" | grep -qF "\"data_dir\":\"$chosen\"" || die "The app does not use the chosen folder."
  curl -fsS "$base/api/health" | grep -q '"people":2' || die "The chosen folder shows other than 2 people."
  quit_app

  mv "$chosen" "$tmp/unplugged"
  launch_app
  wait_until 30 "the app reports the missing data folder" grep -q "server did not start: your data folder.*is not there" "$log"
  [ ! -e "$chosen" ] && [ -z "$(listening "$port")" ] || die "The app started without its chosen data folder."
  quit_app
  rm "$own/data-folder.txt"
  echo "Chosen data folder: the copy is exact, the app uses it, and does not start without it."
}

# download_is STATE: the local model's download is in STATE (ready, downloading, failed, ...), as the app reports it.
download_is() { curl -fsS "$base/api/models/local/download" | grep -q "\"state\":\"$1\""; }

# The local model's download without Hugging Face (`clean` points at a mirror where nothing listens): the app's
# setup screen starts it, it comes from this computer (scripts/share-model.sh, here for 127.0.0.1 only), and the model
# then starts by itself.
check_download() {
  local models="$1" own="$tmp/home/.local/share/shogai" sport lport llama start file
  if [ ! -f "$models/Qwen3.5-0.8B-Q4_K_M.gguf" ] || [ ! -f "$models/Qwen3.5-0.8B-mmproj-F16.gguf" ]; then
    not_checked "the model download (nothing to share in $models; ./scripts/local-llm.sh download)"
    return
  fi
  # The app refuses a download without room for it plus 210 MB (backend/shogai/model_download.py).
  if [ "$(df --output=avail -BM "$tmp" | tail -1 | tr -dc 0-9)" -lt 1000 ]; then
    not_checked "the model download (it needs 1 GB free on the disk of $tmp)"
    return
  fi
  sport="$(free_port)"
  lport="$(free_port)"
  SHOGAI_MODELS_DIR="$models" SHOGAI_SHARE_PORT="$sport" "$ROOT/scripts/share-model.sh" local > "$tmp/share.log" 2>&1 &
  share_pid=$!
  wait_until 10 "this computer shares the model" grep -q "^port $sport" "$tmp/share.log"
  start=$SECONDS
  start_app SHOGAI_LOCAL_LLM_FALLBACK="http://127.0.0.1:$sport" SHOGAI_PROVIDER_TEXT=local \
    SHOGAI_LOCAL_LLM_URL="http://127.0.0.1:$lport/v1"
  wait_until 60 "the setup screen starts the download" grep -q "^GET Qwen3.5-0.8B-Q4_K_M.gguf from 0" "$tmp/share.log"
  wait_until 120 "the download completes" download_is ready
  for file in Qwen3.5-0.8B-Q4_K_M.gguf Qwen3.5-0.8B-mmproj-F16.gguf; do
    cmp -s "$models/$file" "$own/models/$file" || die "The downloaded $file differs from the original."
  done
  wait_until 90 "the downloaded model starts" answers "http://127.0.0.1:$lport/health"
  echo "Model download: with Hugging Face out of reach the app took it from this computer in $((SECONDS - start)) s, and started it."
  llama="$(listening "$lport")"
  quit_app
  gone "$llama" || die "llama-server is still running after the app quit."
  { kill "$share_pid" && wait "$share_pid"; } 2> /dev/null || true
  share_pid=""
  rm -rf "$own/models"
}

# The bundled HEIC decoders, with a photo written by pillow-heif from the development environment (the app cannot
# write HEIC itself).
check_heic() {
  local size
  uv run --quiet --project "$ROOT/backend" python -c '
import sys, pillow_heif
from PIL import Image
pillow_heif.register_heif_opener()
Image.new("RGB", (300, 200), (200, 100, 50)).save(sys.argv[1], format="HEIF")' "$tmp/photo.heic"
  "${clean[@]}" "$app/app/bin/heic2png" "$tmp/photo.heic" "$tmp/photo.png" --max-size 150 > /dev/null || die "The bundled heic2png failed."
  size="$("${clean[@]}" "$app/python/bin/python3" -I -B -c '
import sys
import shogai.photo_meta  # registers pi-heif with Pillow
from PIL import Image
from shogai import heic
from shogai.config import load_settings
with Image.open(sys.argv[1]) as png, Image.open(sys.argv[2]) as photo:
    photo.load()
    print(png.format, png.size, photo.size, heic.converter(load_settings()))' "$tmp/photo.png" "$tmp/photo.heic")"
  [ "$size" = "PNG (150, 100) (300, 200) $app/app/bin/heic2png" ] || die "HEIC check: got $size"
  echo "HEIC: the bundled heic2png converts (the backend picks it) and pi-heif decodes in Python."
}

# The Gemini key in the keyring: a made-up one, in a keyring made for this check, not the user's.
check_keyring() {
  local tool
  for tool in secret-tool gnome-keyring-daemon dbus-run-session; do
    command -v "$tool" > /dev/null || { not_checked "the Gemini key in the keyring ($tool is not installed)"; return; }
  done
  "${clean[@]}" PATH="$(dirname "$(command -v secret-tool)"):/usr/bin:/bin" dbus-run-session -- sh -c '
    echo password | gnome-keyring-daemon --unlock --components=secrets > /dev/null 2>&1
    exec "$1" -I -B -c "
from shogai.keychain import AppKeys
key = \"made-up-key-for-the-check-0123456789\"
keys = AppKeys()
assert keys.gemini is None and keys.error is None, keys.error
keys.set_gemini(key)
assert AppKeys().gemini == key
keys.remove_gemini()
assert AppKeys().gemini is None"' sh "$app/python/bin/python3" 2> "$tmp/keyring.log" \
    || { cat "$tmp/keyring.log" >&2; die "The keyring does not keep the Gemini key."; }
  echo "Keyring: the Gemini key is saved, read back and removed."
}

build
[ "$MODE" != check ] || check
