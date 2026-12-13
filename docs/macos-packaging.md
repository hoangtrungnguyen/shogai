# macOS packaging

TSK-009.1 (bundler), TSK-009.2 (native programs) and TSK-009.3 (the app window) · run 2026-12-13 · Apple M4 (16 GB),
macOS 15 (Darwin 24.3) · Shōgai 0.3.0

**Verdict:** ship the backend as an **embedded, relocatable CPython** (python-build-standalone, the build uv
installs) with the locked dependencies in its own `site-packages`, inside `Shogai.app`. It runs from a copy of the
app with an empty environment, serves the UI and API from the bundle alone, listens on 127.0.0.1 only and writes
nothing into the bundle. It needed no change to how the backend finds its files. PyInstaller also starts, but
needs those paths rewritten and a list of hidden imports kept up to date. py2app was not tried: it has no support
for uv lockfiles and the least maintenance of the three.

`./scripts/macos-app.sh check` builds the app and repeats the check.

## What was compared

| | Embedded CPython (chosen) | PyInstaller 6 (onedir, `.app`) |
|---|---|---|
| Build | `scripts/macos-app.sh`, 30 s | 97 s, plus `--collect-submodules uvicorn shogai` and `places.tsv.gz` by hand |
| Size of the `.app` | 167 MB (Python 53 MB, dependencies 123 MB with their bytecode) | 80 MB |
| Start to first answer | 5 s or less (cold) | 4.2 s |
| Same packages as `uv.lock` | yes: `uv export --frozen`, wheels only | yes, if every dynamic import is listed |
| Backend code changes | one: `python -m shogai` (new `shogai/__main__.py`) | config paths: `VERSION` read as "unknown", the UI gave 404, `scripts/local-llm.sh` not found |
| Starts `llama-server` through `scripts/local-llm.sh` | as from source | needs a new path |
| Tracebacks | source lines, as in development | no source |
| Signing (TSK-009.6) | sign each `.so`, `.dylib` and the `python3.13` binary, then the app | built-in `--codesign-identity` |

Size is the embedded build's one cost. It can shrink later (drop the `.py` files that have bytecode, or the
`openai` and `google` packages' unused parts), but 167 MB compresses to well under 100 MB in a DMG and is not a
problem for a beta.

## Layout

```
Shogai.app/Contents/
  Info.plist                       version from VERSION, arm64, macOS 14+ (proposed), microphone purpose string
  MacOS/Shogai                     the app (desktop/, Tauri, TSK-009.3): starts python3 -I -B -u -m shogai, shows its UI
  Resources/Shogai.icns            from desktop/icons/icon.png (the favicon's mark)
  Resources/python/                CPython 3.13 + site-packages from backend/uv.lock (no pip, Tk, tests)
    lib/python3.13/site-packages/shogai-app.pth   puts Resources/app/backend on sys.path
  Resources/app/                   the repository's layout, so config.py's PROJECT_DIR paths work unchanged
    backend/shogai/  frontend/dist/  scripts/local-llm.sh  VERSION  build-info.env (commit, build date)
    bin/heic2png  bin/llama-server  TSK-009.2; used before any copy on PATH
    lib/libheif.1.dylib  lib/libde265.0.dylib
  Resources/licenses/              native/ (texts and sources of the native programs, the app's Rust crates),
                                   python-packages.txt
```

- `-I` ignores `PYTHON*` variables and the user's site-packages, so nothing installed on the Mac leaks in.
- `-B` with bytecode compiled at build time (`unchecked-hash`, valid whatever the file times become): a signed
  bundle must not be written to, and the check makes the copy read-only to prove it.
- The build fails if any binary links outside the bundle and the system, or if any file names the build Mac's
  folders. The first build found three such leaks, all fixed: uv stamps its install path into libpython's install
  name and into `_sysconfigdata`, console scripts carry `#!` lines with the build path, and bytecode records the
  path it was compiled from. Shipped to beta users, those would have carried the builder's user name.

## What the check proves

`./scripts/macos-app.sh check` copies the app elsewhere, makes it read-only, verifies its signatures and starts the
app itself with `env -i` (PATH `/usr/bin:/bin:/usr/sbin:/sbin`, a fresh HOME and data folder, cwd in that HOME; the
window hidden with `SHOGAI_APP_HIDDEN=1`, so a check does not take the screen). It passes when:

1. the app's server answers `/api/health` (version 0.3.0 read from the bundle; 1–4 s after launch) and serves the
   UI, and the app's window loads that UI;
2. the server listens on `127.0.0.1:<port>` and nothing else (public page off); the app itself listens on nothing;
3. `lsof` shows no file opened by the app or its server from Homebrew, `/usr/local`, a Python.org install,
   `~/.local` (uv), `~/.cache` or the repository;
4. with a job set to the local model (and the model downloaded), the app's server starts the bundled
   `llama-server` (not Homebrew's) on 127.0.0.1, which loads Qwen3.5-0.8B on Metal and answers;
5. SIGTERM (the same path as Cmd+Q) quits the app within 2 s with the server and `llama-server` stopped and nothing
   left listening; after `kill -9` of the app, its server stops by itself within 2 s;
6. no file in the app changed; the bundled HEIC decoders work (below).

This stands in for a Mac without Homebrew, Python, uv or Node. The clean macOS user account test is TSK-009.9.

## Native programs (TSK-009.2)

`scripts/macos-native.sh` builds them from pinned sources (tag and commit checked after cloning) with cmake and
ninja from PyPI, so the build machine needs no Homebrew either. Homebrew's folders are kept out of every search path,
and the build fails if a result links outside the system and the app, is not arm64, or names this Mac's folders.
A part already built from the same pins and options is skipped: the first build takes about 4 minutes, later ones
seconds. `./scripts/macos-native.sh clean` starts over.

| Program | Source | Built as | Licence |
|---|---|---|---|
| `llama-server` | llama.cpp `b12977` (commit `1579b02`, the build Homebrew's 1.1.1 tested in TSK-002) | one static binary, 22 MB: Metal shaders embedded, Accelerate, code for every Apple Silicon chip (`GGML_NATIVE=OFF`); no OpenSSL, OpenMP or downloaded chat UI | MIT, plus the code it vendors (cpp-httplib, nlohmann/json, stb_image, miniaudio, subprocess.h, sha256, xxhash, rotate-bits): MIT, BSD-2, public domain |
| `heic2png` | this repository | Rust, linked to the libheif below, finding it through `@executable_path/../lib` | MIT; its 26 crates MIT, Apache-2.0, Zlib or similar (`crates.txt`) |
| `libheif.1.dylib` | libheif `v1.23.7` | HEIC decoding only, through libde265: no encoders, no AV1, JPEG or VVC codecs, no plugin loading | LGPL-3.0 |
| `libde265.0.dylib` | libde265 `v1.1.3` | HEVC decoder library only | LGPL-3.0 |

The two LGPL libraries are unmodified and linked dynamically, so a user can replace them;
`Resources/licenses/native/SOURCES.txt` names the exact source commits. The Python packages' licences are listed in
`Resources/licenses/python-packages.txt` (all MIT, BSD, Apache-2.0, PSF, MIT-CMU or, for certifi, MPL-2.0); each
package's own licence files stay in its `dist-info` folder.

The app is now 186 MB: Python and its packages 154 MB (pi-heif is smaller than pillow-heif with x265),
`llama-server` 21 MB, libheif and libde265 2.3 MB.

**A GPL library was in the app until this subtask.** pillow-heif's wheel bundles libx265, the GPL-2.0 HEVC encoder,
even though the app only ever reads HEIC. The backend now reads HEIC with pi-heif, the same authors' decode-only
build (libheif and libde265 only). pillow-heif stays as a development dependency so the tests can still write HEIC
files. The app build now fails if any Python package declares a GPL licence or any x265 file is in the bundle.

What the check runs, with an empty environment:

- the bundled `heic2png` converts a HEIC photo to PNG, and the bundled backend picks that copy;
- pi-heif decodes the same photo inside the bundled Python;
- the bundled `llama-server` sees the Metal GPU (serving is checked through the app, above).

### Signing

Every Mach-O file is signed, then the app, which seals all other files; `codesign --verify --strict --deep` must
pass, on the build and on the copied app. `SHOGAI_SIGN_IDENTITY` chooses the identity:

- **Ad hoc (default, `-`):** enough to run on this Mac. No hardened runtime: with ad hoc signatures it refuses to load
  `libpython3.13.dylib` ("mapping process and mapped file (non-platform) have different Team IDs"). Tested
  2026-12-13.
- **Developer ID (TSK-009.6):** adds the hardened runtime and a secure timestamp, as notarization requires. All
  files then share one Team ID, so library validation passes. `llama-server` already runs under the hardened runtime
  with Metal (tested ad hoc); whether Python needs entitlements under it is checked once the account exists.

## The app (TSK-009.3)

`desktop/` is the app's executable: Tauri 2.13 (wry and tao, the system's WebKit), no IPC, plugins or Tauri bundler.
`scripts/macos-native.sh` builds it with cargo like heic2png and `scripts/macos-app.sh` puts it in
`Contents/MacOS/Shogai`. It does three things:

- **Starts the backend** with the bundled Python on 127.0.0.1 (always; `SHOGAI_HOST` is not taken from outside),
  the public page off unless `SHOGAI_PUBLIC_PORT` is set, and `SHOGAI_DESKTOP=1`. Port **47800**, fixed: WebKit keeps
  the UI's saved Advisor and Review chats per origin, so a new port each launch would hide them. If another program
  holds 47800, a free port is used for that run and the log says so. Data: `SHOGAI_DATA_DIR`, else
  `~/Library/Application Support/Shogai` (the location proposed in TSK-009; importing an existing `data/` is
  TSK-009.4). Log: `~/Library/Logs/Shogai/shogai.log`, the previous run's kept as `shogai.previous.log`.
- **Shows the UI** in a window: a start page from the binary until `/api/health` answers, then the backend's own
  page, so the UI is the same as in a browser. If the server does not start or stops, the window says so and names
  the log. Pages of other sites, `target="_blank"` links and `window.open` go to the default browser; downloads go
  to `~/Downloads` and are shown in Finder; files dropped on the Consume page reach the page (Tauri's own drop
  handler is off).
- **Quits cleanly**: closing the window, Cmd+Q, Quit in the Dock, logging out and SIGTERM/SIGINT/SIGHUP all take
  one path. The window hides at once; the server gets SIGTERM, finishes running jobs (up to `SHOGAI_SHUTDOWN_GRACE`,
  240 s) and stops the local model it started; the app then quits. A server still running 15 s after that is
  killed, and so is any `llama-server` of this app left behind.

In the backend, `SHOGAI_DESKTOP=1` starts the local model when a job uses it, as `./scripts/local-llm.sh ensure` does
for `local.sh` (in Python, so a Mac without `python3` can run it; `SHOGAI_LOCAL_LLM_AUTOSTART` applies), stops what
it started on exit, and turns off uvicorn's request log, whose lines name people (`/api/people/<name>`). The app also
passes `SHOGAI_PARENT_PID`: if the app dies without stopping the server, the server stops itself.

What building it found, each fixed and covered by the check or a test:

| Finding | Effect without the fix | Fix |
|---|---|---|
| wry implements none of WebKit's panels for `alert()`, `confirm()` and `prompt()` | in the window `confirm()` returns false at once, so every "Delete …?" and "Discard …?" in the UI silently does nothing | `desktop/src/appkit.rs` adds them to wry's UI delegate class: sheets on the window, like Safari's |
| tao does not answer AppKit's terminate request | Cmd+Q, Dock Quit and logout end the process at once, the server still running | the app answers "terminate later", stops the server, then lets AppKit quit |
| Rust's `Command` on macOS passes the parent's blocked signals to the child | the server never sees the SIGTERM that should stop it (nor the one it sends itself when the app dies) | the mask is cleared in the child before `exec` |
| A quit requested from a main-queue block waits inside that block | the "quit now" answer, queued behind it, never runs: the app hangs after stopping the server | the quit is requested through the run loop instead |
| `window.open` returns null when the address goes to the default browser | the Google Calendar button reports a blocked tab | a small page script reports the tab as opened |

Not yet tried by hand (the check cannot click inside the window): the confirm and prompt sheets, the microphone
(macOS asks for it on the first recording; `NSMicrophoneUsageDescription` is set, and with a Developer ID the app is
signed with `desktop/entitlements.plist`), links to the default browser, the CSV download and dropping files.
The window was seen working on a copy of 8 people's folders. These belong to the TSK-009.9 checklist, or a quick
run of the built app on a regular desktop Space.

The app's Rust crates (203, as built for arm64 macOS) are listed with their licences in
`Resources/licenses/native/desktop/crates.txt`, each crate's own licence files beside it. All are MIT, Apache-2.0,
Zlib, Unicode-3.0 or similar, except five MPL-2.0 crates (CSS parsing used by Tauri's HTML handling, unmodified; the
MPL asks for the notice and a pointer to the source, both there). The 12 crates whose packages have no licence file
get a NOTICE with their licence, authors and source, and the standard texts are in `native/rust-standard/`. The
build fails if a crate is GPL or LGPL only.

The app is now 199 MB (the executable 10.5 MB).

## Not in the bundle yet

| Item | Subtask |
|---|---|
| Data folder: confirm `~/Library/Application Support/Shogai` (the app's default since TSK-009.3), import an existing `data/` with a backup first; the Gemini key without `backend/.env` (the app has none, so Gemini is off) | TSK-009.4 |
| A way to turn the public page on in the app (off unless `SHOGAI_PUBLIC_PORT` is set) | open |
| Model download on first launch; `local-llm.sh ensure` needs `python3`, which a clean Mac lacks, so the app must use `serve` | TSK-009.5 |
| Developer ID signing (`SHOGAI_SIGN_IDENTITY`; the hardened runtime and the microphone entitlement come with it), notarization, DMG; bundle id `app.shogai.Shogai` is a placeholder, and changing it later loses what WebKit keeps for the window (saved chats). The bundle is assembled by `scripts/macos-app.sh`, not Tauri's bundler: whether that bundler can hold the Python tree is open | TSK-009.6 |
| Pin the exact Python patch release (today: whatever 3.13 uv has, 3.13.5) | TSK-009.6 |
| Licence texts of the libraries python-build-standalone links into Python (OpenSSL, SQLite, libffi and others; only CPython's `LICENSE.txt` ships today), from its full distribution | TSK-009.6 |

## Local model for the package

The model is now Qwen3.5-0.8B Q4_K_M from `unsloth/Qwen3.5-0.8B-GGUF` (owner, 2026-12-13), pinned to commit
`6ab4614` with SHA256 in `scripts/local-llm.sh`; its vision projector is that repository's `mmproj-F16.gguf`
(205 MB; unsloth publishes no smaller one). Measured with `scripts/local-llm-bench.py` (peak footprint + mapped
weights; budget 1 GB):

| Context | 4k | 8k (default) | 16k | 32k |
|---|---|---|---|---|
| With vision (`./scripts/local-llm.sh` default) | 1033 MB (over) | 1082 MB (over) | 1189 MB (over) | 1390 MB (over) |
| Without vision (`SHOGAI_LOCAL_LLM_VISION=off`) | 845 MB | 850 MB | 953 MB | not run |
| Generation | 53 tok/s | 51 tok/s | 45 tok/s | 49 tok/s |

**Vision does not fit the 1 GB budget with this model.** VisionPsy2-850M's q8 projector was 114 MB and kept it under
(982 MB at 8k). Without the projector Qwen3.5-0.8B fits at every size up to 16k. This needs the owner's call before
TSK-009.5 decides what the install downloads: ship without vision (photos stay on the cloud model), accept about
1.1 GB, or find a smaller projector.

Every bench case passes at every size, the tool call and thinking cases included (VisionPsy2-850M failed both). The
app's advisor prompt still gets the right tool in 2 of 6 questions. On note analysis (TSK-002.2) Qwen3.5-0.8B scored
lower than VisionPsy2-850M: 18% of Gemini's facts against 31%, 1.4 out of 5 against 2.2.
