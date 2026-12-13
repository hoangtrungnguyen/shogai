#!/usr/bin/env bash
# Build the native programs Shogai.app ships, from pinned sources, without Homebrew (TSK-009.2):
#   heic2png      HEIC -> PNG, linked to libheif + libde265 (HEVC decoding only), shipped as dylibs
#   llama-server  llama.cpp's server, one static binary with Metal, for every Apple Silicon Mac (M1 and later)
#   Shogai        the app's own executable (desktop/, Tauri, TSK-009.3): starts the backend, shows its UI
# Results: build/native/out/{bin,lib,macos,licenses}; scripts/macos-app.sh copies them into the app. A part already built
# from the same pins and options is skipped, so only the first build is slow.
#
#   ./scripts/macos-native.sh          build what is missing
#   ./scripts/macos-native.sh clean    delete build/native and start over next time
#
# Needs (build machine only): git, cargo, uv (runs pinned cmake and ninja from PyPI) and the Xcode command line
# tools. Homebrew may be installed: its folders are kept out of every search path, and the results are checked.
#
# Environment (optional):
#   SHOGAI_NATIVE_DIR   build folder (default build/native)
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-build}"
case "$MODE" in
  build | clean) ;;
  -h | --help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: build, clean)" ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NATIVE="${SHOGAI_NATIVE_DIR:-$ROOT/build/native}"
if [ "$MODE" = clean ]; then
  rm -rf "$NATIVE"
  echo "Deleted $NATIVE"
  exit 0
fi

[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || die "Builds for Apple Silicon: run it on an arm64 Mac."
for tool in git cargo uv xcrun; do
  command -v "$tool" > /dev/null || die "$tool is needed to build the native programs."
done
CARGO_BIN="$(dirname "$(command -v cargo)")"  # found now: PATH is narrowed below

# name  tag  commit  repository  (the commit is checked after cloning: a moved tag fails the build)
LIBDE265=(libde265 v1.1.3 ba62bf4cfb3242f3bf0a45617ff09e35236e4d82 https://github.com/strukturag/libde265)
LIBHEIF=(libheif v1.23.7 12a259a5882dd99d45ec5fc77e296a3b620d1e2e https://github.com/strukturag/libheif)
LLAMA=(llama.cpp b12977 1579b02545274244eb159d204218d8dfab37baf0 https://github.com/ggml-org/llama.cpp)
CMAKE_VERSION=4.5.1
NINJA_VERSION=1.13.0
export MACOSX_DEPLOYMENT_TARGET=14.0

SRC="$NATIVE/src"
PREFIX="$NATIVE/prefix"  # libde265 and libheif, installed for heic2png to link against
OUT="$NATIVE/out"
TOOLS="$NATIVE/tools"
mkdir -p "$SRC" "$PREFIX" "$OUT/bin" "$OUT/lib" "$OUT/licenses"

# Build tools from PyPI, pinned, in their own environment.
if ! "$TOOLS/bin/cmake" --version 2> /dev/null | grep -q "$CMAKE_VERSION"; then
  rm -rf "$TOOLS"
  uv venv --quiet "$TOOLS"
  uv pip install --quiet --python "$TOOLS/bin/python" "cmake==$CMAKE_VERSION" "ninja==$NINJA_VERSION"
fi
export PATH="$TOOLS/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# Nothing found through pkg-config but what is built here (pkg-config itself is not needed).
export PKG_CONFIG_LIBDIR="$PREFIX/lib/pkgconfig"
unset PKG_CONFIG_PATH CPATH LIBRARY_PATH CPLUS_INCLUDE_PATH C_INCLUDE_PATH

CMAKE_COMMON=(
  -G Ninja
  -DCMAKE_BUILD_TYPE=Release
  -DCMAKE_OSX_ARCHITECTURES=arm64
  -DCMAKE_OSX_DEPLOYMENT_TARGET="$MACOSX_DEPLOYMENT_TARGET"
  -DCMAKE_INSTALL_PREFIX="$PREFIX"
  -DCMAKE_PREFIX_PATH="$PREFIX"
  -DCMAKE_IGNORE_PREFIX_PATH="/opt/homebrew;/usr/local;/opt/local"
  -DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF
  -DCMAKE_FIND_FRAMEWORK=LAST
  -DCMAKE_INSTALL_NAME_DIR=@rpath  # dylibs are found next to whoever loads them, wherever the app is
  -DCMAKE_INSTALL_RPATH=@loader_path
  # Source paths compiled into assert messages and debug info start at /shogai-native, not at this Mac's folders
  # (they would carry the builder's user name to every user).
  -DCMAKE_C_FLAGS="-ffile-prefix-map=$NATIVE=/shogai-native"
  -DCMAKE_CXX_FLAGS="-ffile-prefix-map=$NATIVE=/shogai-native"
)

# fetch NAME TAG COMMIT URL: a shallow clone of the tag, checked against the pinned commit.
fetch() {
  local dir="$SRC/$1"
  if [ -d "$dir" ] && [ "$(git -C "$dir" rev-parse HEAD)" = "$3" ]; then
    return 0
  fi
  rm -rf "$dir"
  echo "Fetching $1 $2 ..."
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$2" "$4" "$dir"
  [ "$(git -C "$dir" rev-parse HEAD)" = "$3" ] || die "$1 $2 is not commit $3 any more: check the tag before updating the pin."
}

# done_already NAME STAMP: was NAME built with exactly this STAMP (pins and options)?
done_already() { [ -f "$NATIVE/.stamp-$1" ] && [ "$(cat "$NATIVE/.stamp-$1")" = "$2" ]; }
mark_done() { echo "$2" > "$NATIVE/.stamp-$1"; }

# ------------------------------------------------------------------ libde265 (LGPL-3.0): HEVC decoder
DE265_OPTS=(-DBUILD_SHARED_LIBS=ON -DENABLE_SDL=OFF -DENABLE_DECODER=OFF -DENABLE_ENCODER=OFF
  -DENABLE_SHERLOCK265=OFF)
stamp="${LIBDE265[*]} ${DE265_OPTS[*]} ${CMAKE_COMMON[*]}"
if ! done_already libde265 "$stamp"; then
  fetch "${LIBDE265[@]}"
  echo "Building libde265 ..."
  rm -rf "$NATIVE/build-libde265"
  cmake -S "$SRC/libde265" -B "$NATIVE/build-libde265" "${CMAKE_COMMON[@]}" "${DE265_OPTS[@]}" > /dev/null
  cmake --build "$NATIVE/build-libde265" > /dev/null
  cmake --install "$NATIVE/build-libde265" > /dev/null
  mark_done libde265 "$stamp"
fi

# ------------------------------------------------------------------ libheif (LGPL-3.0): HEIF container
# Decoding HEVC (iPhone photos) through libde265 only: no encoders, no AV1/JPEG/VVC codecs, no plugins to load.
HEIF_OPTS=(-DBUILD_SHARED_LIBS=ON -DENABLE_PLUGIN_LOADING=OFF -DWITH_LIBDE265=ON -DWITH_LIBDE265_PLUGIN=OFF
  -DWITH_X265=OFF -DWITH_X264=OFF -DWITH_KVAZAAR=OFF -DWITH_UVG266=OFF -DWITH_VVDEC=OFF -DWITH_VVENC=OFF
  -DWITH_OpenH264_DECODER=OFF -DWITH_DAV1D=OFF -DWITH_AOM_DECODER=OFF -DWITH_AOM_ENCODER=OFF -DWITH_SvtEnc=OFF
  -DWITH_RAV1E=OFF -DWITH_JPEG_DECODER=OFF -DWITH_JPEG_ENCODER=OFF -DWITH_OpenJPEG_DECODER=OFF
  -DWITH_OpenJPEG_ENCODER=OFF -DWITH_FFMPEG_DECODER=OFF -DWITH_OPENJPH_ENCODER=OFF -DWITH_UNCOMPRESSED_CODEC=OFF
  -DWITH_WEBCODECS=OFF -DWITH_LIBSHARPYUV=OFF -DWITH_HEADER_COMPRESSION=OFF -DWITH_EXAMPLES=OFF
  -DWITH_EXAMPLE_HEIF_THUMB=OFF -DWITH_EXAMPLE_HEIF_VIEW=OFF -DWITH_GDK_PIXBUF=OFF -DBUILD_TESTING=OFF
  -DBUILD_DOCUMENTATION=OFF -DWITH_FUZZERS=OFF)
stamp="${LIBHEIF[*]} ${HEIF_OPTS[*]} ${CMAKE_COMMON[*]} $(cat "$NATIVE/.stamp-libde265")"
if ! done_already libheif "$stamp"; then
  fetch "${LIBHEIF[@]}"
  echo "Building libheif ..."
  rm -rf "$NATIVE/build-libheif"
  cmake -S "$SRC/libheif" -B "$NATIVE/build-libheif" "${CMAKE_COMMON[@]}" "${HEIF_OPTS[@]}" > /dev/null 2>&1 \
    || die "libheif did not configure: cmake -S $SRC/libheif -B $NATIVE/build-libheif shows why" 
  cmake --build "$NATIVE/build-libheif" > /dev/null
  cmake --install "$NATIVE/build-libheif" > /dev/null
  mark_done libheif "$stamp"
fi

# ------------------------------------------------------------------ heic2png (MIT), against the libheif above
# system-deps takes libheif from these variables instead of pkg-config; the rpath finds it in the app's lib/.
stamp="heic2png remap $(cat "$ROOT/heic2png/Cargo.lock" "$ROOT/heic2png/Cargo.toml" "$ROOT"/heic2png/src/*.rs | shasum -a 256) $(cat "$NATIVE/.stamp-libheif")"
if ! done_already heic2png "$stamp"; then
  echo "Building heic2png ..."
  SYSTEM_DEPS_LIBHEIF_NO_PKG_CONFIG=1 \
  SYSTEM_DEPS_LIBHEIF_LIB=heif \
  SYSTEM_DEPS_LIBHEIF_SEARCH_NATIVE="$PREFIX/lib" \
  SYSTEM_DEPS_LIBHEIF_INCLUDE="$PREFIX/include" \
  CARGO_TARGET_DIR="$NATIVE/build-heic2png" \
  RUSTFLAGS="-C link-arg=-Wl,-rpath,@executable_path/../lib --remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo --remap-path-prefix=$ROOT=/shogai" \
  PATH="$CARGO_BIN:$PATH" \
    cargo build --quiet --release --locked --manifest-path "$ROOT/heic2png/Cargo.toml"
  mark_done heic2png "$stamp"
fi

# ------------------------------------------------------------------ the app's executable (desktop/, MIT), Tauri
stamp="desktop remap $(cat "$ROOT/desktop/Cargo.lock" "$ROOT/desktop/Cargo.toml" "$ROOT/desktop/build.rs" \
  "$ROOT/desktop/tauri.conf.json" "$ROOT"/desktop/src/*.rs "$ROOT"/desktop/splash/* "$ROOT"/desktop/icons/* | shasum -a 256)"
if ! done_already desktop "$stamp"; then
  echo "Building the app's executable (Tauri; a few minutes the first time) ..."
  CARGO_TARGET_DIR="$NATIVE/build-desktop" \
  RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo --remap-path-prefix=$ROOT=/shogai" \
  PATH="$CARGO_BIN:$PATH" \
    cargo build --quiet --release --locked --manifest-path "$ROOT/desktop/Cargo.toml"
  mark_done desktop "$stamp"
fi

# ------------------------------------------------------------------ llama-server (MIT), static, Metal
# GGML_NATIVE=OFF: code for every Apple Silicon chip, not only this Mac's. The Metal shaders are embedded.
# No OpenSSL (the app talks to it over 127.0.0.1), no OpenMP (Homebrew's libomp), and no prebuilt chat UI fetched
# from Hugging Face at build time (the app starts it with --no-webui).
LLAMA_OPTS=(-DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON
  -DGGML_OPENMP=OFF -DGGML_BLAS=ON -DGGML_BLAS_VENDOR=Apple -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_UI=OFF
  -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_CONNECT=OFF -DLLAMA_LLGUIDANCE=OFF -DLLAMA_BUILD_TESTS=OFF
  -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_APP=OFF
  -DLLAMA_BUILD_IS_DEV=OFF -DLLAMA_BUILD_NUMBER="${LLAMA[1]#b}")  # the shallow clone cannot count its commits
stamp="${LLAMA[*]} ${LLAMA_OPTS[*]} ${CMAKE_COMMON[*]}"
if ! done_already llama-server "$stamp"; then
  fetch "${LLAMA[@]}"
  echo "Building llama-server (a few minutes) ..."
  rm -rf "$NATIVE/build-llama"
  cmake -S "$SRC/llama.cpp" -B "$NATIVE/build-llama" "${CMAKE_COMMON[@]}" "${LLAMA_OPTS[@]}" > "$NATIVE/llama-cmake.log"
  if grep -n "DOWNLOAD\|Downloading" "$NATIVE/llama-cmake.log"; then die "llama.cpp's configure step downloaded something."; fi
  cmake --build "$NATIVE/build-llama" --target llama-server > "$NATIVE/llama-build.log" \
    || { tail -30 "$NATIVE/llama-build.log" >&2; die "llama-server did not build (log: $NATIVE/llama-build.log)"; }
  mark_done llama-server "$stamp"
fi

# ------------------------------------------------------------------ results
rm -rf "$OUT"
mkdir -p "$OUT/bin" "$OUT/lib" "$OUT/macos" "$OUT/licenses"
cp "$NATIVE/build-heic2png/release/heic2png" "$OUT/bin/"
cp "$NATIVE/build-desktop/release/Shogai" "$OUT/macos/"
cp "$NATIVE/build-llama/bin/llama-server" "$OUT/bin/"
# The dylibs under the names they are linked by (their install names), not the versioned file names.
for lib in libheif libde265; do
  real="$(otool -D "$PREFIX/lib/$lib.dylib" | tail -1)"
  cp "$PREFIX/lib/$lib.dylib" "$OUT/lib/${real#@rpath/}"
done
chmod u+w "$OUT"/bin/* "$OUT"/lib/* "$OUT"/macos/*

mkdir -p "$OUT/licenses/libde265" "$OUT/licenses/libheif" "$OUT/licenses/llama.cpp"
cp "$SRC/libde265/COPYING" "$OUT/licenses/libde265/COPYING"
cp "$SRC/libheif/COPYING" "$OUT/licenses/libheif/COPYING"
cp "$SRC/llama.cpp/LICENSE" "$OUT/licenses/llama.cpp/LICENSE"
[ -d "$SRC/llama.cpp/licenses" ] && cp "$SRC/llama.cpp/licenses/"* "$OUT/licenses/llama.cpp/"
# Code vendored into llama-server, with its own licences: as files, or as text inside the header.
V="$SRC/llama.cpp/vendor"
cp "$V/cpp-httplib/LICENSE" "$OUT/licenses/llama.cpp/LICENSE-cpp-httplib"
cp "$V/hash/sha256/LICENSE" "$OUT/licenses/llama.cpp/LICENSE-sha256"
cp "$V/hash/xxhash/LICENSE" "$OUT/licenses/llama.cpp/LICENSE-xxhash"
cp "$V/hash/rotate-bits/LICENSE.md" "$OUT/licenses/llama.cpp/LICENSE-rotate-bits.md"
sed -n '/^This software is available under 2 licenses/,$p' "$V/stb/stb_image.h" > "$OUT/licenses/llama.cpp/LICENSE-stb_image"
sed -n '/^This software is available as a choice of the following licenses/,$p' "$V/miniaudio/miniaudio.h" \
  > "$OUT/licenses/llama.cpp/LICENSE-miniaudio"
sed -n '1,/unlicense.org/p' "$V/sheredom/subprocess.h" > "$OUT/licenses/llama.cpp/LICENSE-subprocess"
for f in "$OUT"/licenses/llama.cpp/*; do [ -s "$f" ] || die "Empty licence text: $f (the vendored file changed)"; done
cat > "$OUT/licenses/SOURCES.txt" <<EOF
Native programs in Shōgai, built by scripts/macos-native.sh from these sources:

libde265 ${LIBDE265[1]} (commit ${LIBDE265[2]}), LGPL-3.0: ${LIBDE265[3]}
libheif ${LIBHEIF[1]} (commit ${LIBHEIF[2]}), LGPL-3.0: ${LIBHEIF[3]}
llama.cpp ${LLAMA[1]} (commit ${LLAMA[2]}), MIT: ${LLAMA[3]}
heic2png (part of Shōgai), MIT, with the Rust crates listed in heic2png/crates.txt
Shogai, the app's executable (part of Shōgai), MIT, with Tauri and the Rust crates listed in desktop/crates.txt

libde265 and libheif are unmodified and linked dynamically (Contents/Resources/app/lib); you may replace them with
your own build of the same libraries. The exact source of each is the commit above.
EOF
# A Rust program's crates and their licences (from Cargo.lock, as built for this Mac): crates.txt and each crate's
# licence files, in licenses/<name>/. A crate whose package has no licence file gets a NOTICE (licence, authors,
# source) pointing to the standard texts in licenses/rust-standard/.
crate_licences() {
  local crate_dir="$1" name="$2" dest="$OUT/licenses/$2" crate dir licence authors repo
  mkdir -p "$dest"
  (cd "$crate_dir" && PATH="$CARGO_BIN:$PATH" cargo metadata --quiet --format-version 1 --locked \
    --filter-platform aarch64-apple-darwin) | python3 -c '
import json, os, sys
meta = json.load(sys.stdin)
nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
pkgs = {p["id"]: p for p in meta["packages"]}
root = meta["resolve"]["root"]
seen, todo = set(), [root]
while todo:  # normal dependencies only: what is linked into the binary
    pid = todo.pop()
    if pid in seen:
        continue
    seen.add(pid)
    for dep in nodes[pid]["deps"]:
        if any(k["kind"] is None for k in dep["dep_kinds"]):
            todo.append(dep["pkg"])
for pid in sorted(seen, key=lambda i: pkgs[i]["name"]):
    p = pkgs[pid]
    print("%s %s: %s" % (p["name"], p["version"], p.get("license") or "see its licence file"))
    if pid != root:
        print("\t".join([p["name"] + "-" + p["version"], os.path.dirname(p["manifest_path"]), p.get("license") or "",
                         ", ".join(p.get("authors") or []) or "see the source", p.get("repository") or "crates.io"]),
              file=sys.stderr)
' > "$dest/crates.txt" 2> "$NATIVE/crate-dirs.txt"
  while IFS=$'\t' read -r crate dir licence authors repo; do
    mkdir -p "$dest/$crate"
    find "$dir" -maxdepth 1 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'UNLICENSE*' -o -iname 'NOTICE*' \) \
      -exec cp {} "$dest/$crate/" \;
    if [ -z "$(ls "$dest/$crate")" ]; then
      echo "$licence" | grep -qE 'MIT|Apache-2.0|Zlib|MPL-2.0' || die "$crate ($licence) ships no licence file and no standard text here fits."
      printf '%s\nLicence: %s\nAuthors: %s\nSource: %s\n\nIts package has no licence file: the licence texts are in ../../rust-standard/.\n' \
        "$crate" "$licence" "$authors" "$repo" > "$dest/$crate/NOTICE"
    fi
  done < "$NATIVE/crate-dirs.txt"
  # No GPL or LGPL code is statically linked into a Rust program.
  if grep -E 'GPL' "$dest/crates.txt" | grep -vE 'OR [^:]*(MIT|Apache)|(MIT|Apache)[^:]* OR'; then
    die "$name links copyleft crates (above)."
  fi
}
mkdir -p "$OUT/licenses/rust-standard"
cp "$(find "${CARGO_HOME:-$HOME/.cargo}/registry/src" -path '*/tauri-2.*/LICENSE-APACHE-2.0' | head -1)" \
  "$OUT/licenses/rust-standard/Apache-2.0.txt"
cat > "$OUT/licenses/rust-standard/MIT.txt" <<'EOF'
MIT License

Copyright (c) the authors named in the crate's NOTICE

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
EOF
cat > "$OUT/licenses/rust-standard/Zlib.txt" <<'EOF'
zlib License

Copyright (c) the authors named in the crate's NOTICE

This software is provided 'as-is', without any express or implied warranty. In no event will the authors be held
liable for any damages arising from the use of this software.

Permission is granted to anyone to use this software for any purpose, including commercial applications, and to alter
it and redistribute it freely, subject to the following restrictions:

1. The origin of this software must not be misrepresented; you must not claim that you wrote the original software.
   If you use this software in a product, an acknowledgment in the product documentation would be appreciated but is
   not required.
2. Altered source versions must be plainly marked as such, and must not be misrepresented as being the original
   software.
3. This notice may not be removed or altered from any source distribution.
EOF
# MPL-2.0: selectors (CSS parsing in Tauri's HTML handling, unmodified) ships none; its sibling cssparser does.
cp "$(find "${CARGO_HOME:-$HOME/.cargo}/registry/src" -path '*/cssparser-0.*/LICENSE' | head -1)" \
  "$OUT/licenses/rust-standard/MPL-2.0.txt"
for f in Apache-2.0 MPL-2.0; do
  [ -s "$OUT/licenses/rust-standard/$f.txt" ] || die "No $f text found in the cargo registry."
done
crate_licences "$ROOT/heic2png" heic2png
crate_licences "$ROOT/desktop" desktop

# ------------------------------------------------------------------ checks
for exe in "$OUT"/bin/* "$OUT"/lib/* "$OUT"/macos/*; do
  otool -L "$exe" | tail -n +2 | grep -vE '^\s+(/usr/lib/|/System/Library/|@rpath/|@loader_path/|@executable_path/)' \
    && die "$(basename "$exe") links outside the system and the app (above)."
  lipo -archs "$exe" | grep -qx arm64 || die "$(basename "$exe") is not arm64."
done
otool -l "$OUT/bin/heic2png" | grep -q '@executable_path/../lib' || die "heic2png has no rpath to the app's lib/."
leaks="$(grep -rlF -e "$HOME" -e "$ROOT" "$OUT/bin" "$OUT/lib" "$OUT/macos" || true)"
[ -z "$leaks" ] || die "These name this Mac's folders (a path not remapped):"$'\n'"$leaks"
"$OUT/bin/llama-server" --version 2>&1 | grep -q "${LLAMA[1]#b}" || die "llama-server does not report build ${LLAMA[1]}."
echo "Native programs ready in $OUT: $(cd "$OUT" && ls bin lib macos | grep -v ':' | tr '\n' ' ')"
