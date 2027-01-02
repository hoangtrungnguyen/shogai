# macOS packaging

TSK-009.1 (bundler), TSK-009.2 (native programs), TSK-009.3 (the app window), TSK-009.4 (data folder, import,
Gemini key), TSK-009.5 (model download), TSK-009.6 (DMG and release gate; signing and notarization wait for the
Apple Developer account) and TSK-009.8 (privacy and offline checks) · run 2026-12-13/14 · Apple M4 (16 GB), macOS 15 (Darwin 24.3) · Shōgai 0.3.0

**Verdict:** ship the backend as an **embedded, relocatable CPython** (python-build-standalone, one pinned build) with the locked dependencies in its own `site-packages`, inside `Shogai.app`. It runs from a copy of the
app with an empty environment, serves the UI and API from the bundle alone, listens on 127.0.0.1 only and writes
nothing into the bundle. It needed no change to how the backend finds its files. PyInstaller also starts, but
needs those paths rewritten and a list of hidden imports kept up to date. py2app was not tried: it has no support
for uv lockfiles and the least maintenance of the three.

`./scripts/macos-app.sh check` builds the app and repeats the check; `./scripts/release.sh` runs every test suite,
then builds the DMG and checks the app copied out of it.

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
  Resources/python/                CPython 3.13.13 + site-packages from backend/uv.lock (no pip, Tk, tests, libpython)
    lib/python3.13/site-packages/shogai-app.pth   puts Resources/app/backend on sys.path
  Resources/app/                   the repository's layout, so config.py's PROJECT_DIR paths work unchanged
    backend/shogai/  frontend/dist/  scripts/local-llm.sh  VERSION  build-info.env (commit, build date)
    bin/heic2png  bin/llama-server  TSK-009.2; used before any copy on PATH
    lib/libheif.1.dylib  lib/libde265.0.dylib
  Resources/licenses/              native/ (texts and sources of the native programs, the app's Rust crates),
                                   python/ (CPython and the libraries in it, README.txt says which module uses
                                   which), python-packages.txt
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
   the public profile is off (`/api/health` says so; `/api/me`, `/api/public`, `/llms.txt` and `/ask.html` answer 404);
3. `lsof` shows no file opened by the app or its server from Homebrew, `/usr/local`, a Python.org install,
   `~/.local` (uv), `~/.cache` or the repository;
4. with a job set to the local model (and the model downloaded), the app's server starts the bundled
   `llama-server` (not Homebrew's) on 127.0.0.1, which loads Qwen3.5-0.8B on Metal and answers;
5. SIGTERM (the same path as Cmd+Q) quits the app within 2 s with the server and `llama-server` stopped and nothing
   left listening; after `kill -9` of the app, its server stops by itself within 2 s;
6. without `SHOGAI_DATA_DIR`, the data is in `~/Library/Application Support/Shogai/data`, that folder and its parent
   readable only by you; an import is refused while the server runs;
7. an import of a small source checkout (two people, a 2 MB photo, a cache) through the bundled Python backs up the
   app's data first (archive mode 600, holding the old profile), leaves a copy `diff -r` finds identical, without the
   cache, and the app then lists the two people; copied to another folder, those people show once that folder is the
   chosen one, and the app does not start (nor create the folder) when it is gone;
8. the window's setup screen downloads the local model by itself into `~/Library/Application Support/Shogai/models`,
   from `scripts/model-mirror.py` serving the files already downloaded on this Mac at Hugging Face's paths (no
   738 MB download per check; skipped when they aren't there). The mirror cuts the connection after 100 MB: the app
   reports the failure, a retry resumes at byte 100,000,000, both files pass their SHA256, and the server then
   starts the model with vision. Every other app in the check gets a mirror where nothing listens;
9. no file in the app changed; the bundled HEIC decoders work (below);
10. an offline session makes no outbound connection and leaves no planted personal detail in a log, a cache or a
    crash report (`scripts/privacy-check.sh`, see "Privacy and offline");
11. the app updates itself to a version 99.0.0 of the same build, from a stand-in for GitHub on this Mac, with Restart
    to update and by quitting, and goes back when the new version can't start (see "Updates"). Every other app in the
    check has updates off.

`./scripts/macos-app.sh dmg` runs the same check on the app copied out of the DMG, after checking that the DMG holds
exactly the built app (`diff -r`) and a link to `/Applications`. A check this Mac cannot run (no downloaded model to
use for 4, 8 and 10, or under 1 GB free disk for 8) prints "Not checked: …" and the rest goes on; with
`SHOGAI_CHECK_ALL=1`, as `scripts/release.sh` sets it, it fails the run.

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
  About me and the public page off (`SHOGAI_PUBLIC_PROFILE=off`, `SHOGAI_PUBLIC_PORT=0`, unless its environment sets
  them), and `SHOGAI_DESKTOP=1`. Port **47800**, fixed: WebKit keeps
  the UI's saved Advisor and Review chats per origin, so a new port each launch would hide them. If another program
  holds 47800, a free port is used for that run and the log says so. Data: `SHOGAI_DATA_DIR`, else the folder chosen
  in the app, else `~/Library/Application Support/Shogai/data` (TSK-009.4, below). Log: `~/Library/Logs/Shogai/shogai.log`, the
  previous run's kept as `shogai.previous.log`.
- **Shows the UI** in a window: a start page from the binary until `/api/health` answers, then the backend's own
  page, so the UI is the same as in a browser. If the server does not start or stops, the window says so and names
  the log. Pages of other sites, `target="_blank"` links and `window.open` go to the default browser; downloads go
  to `~/Downloads` and are shown in Finder; files dropped on the Consume page reach the page (Tauri's own drop
  handler is off).
- **Quits cleanly**: closing the window, Cmd+Q, Quit in the Dock, logging out and SIGTERM/SIGINT/SIGHUP all take
  one path. The window hides at once; the server gets SIGTERM, finishes running jobs (up to `SHOGAI_SHUTDOWN_GRACE`,
  240 s) and stops the local model it started; the app then quits. A server still running 15 s after that is
  killed, and so is any `llama-server` of this app left behind.

In the backend, `SHOGAI_DESKTOP=1` starts the local model when a job uses it, at launch and as soon as a job is
switched to Local on the Models page, as `./scripts/local-llm.sh ensure` does for `local.sh` (in Python, so a Mac
without `python3` can run it; `SHOGAI_LOCAL_LLM_AUTOSTART` applies), stops what it started on exit, and turns off
uvicorn's request log, whose lines name people (`/api/people/<name>`). The app also passes `SHOGAI_PARENT_PID`: if
the app dies without stopping the server, the server stops itself. Its local model listens on 127.0.0.1:47801, not
on `local-llm.sh`'s 8095: the backend takes whatever answers on its model's port for its own model, so a
llama-server run from source or Homebrew on 8095 showed as the app's, hid the Download row and would have been
stopped by the Models page's Stop (TSK-009.9). `SHOGAI_LOCAL_LLM_URL` set for the app still wins (the checks use it).

What building it found, each fixed and covered by the check or a test:

| Finding | Effect without the fix | Fix |
|---|---|---|
| wry implements none of WebKit's panels for `alert()`, `confirm()` and `prompt()` | in the window `confirm()` returns false at once, so every "Delete …?" and "Discard …?" in the UI silently does nothing | `desktop/src/appkit.rs` adds them to wry's UI delegate class: sheets on the window, like Safari's |
| tao does not answer AppKit's terminate request | Cmd+Q, Dock Quit and logout end the process at once, the server still running | the app answers "terminate later", stops the server, then lets AppKit quit |
| Rust's `Command` on macOS passes the parent's blocked signals to the child | the server never sees the SIGTERM that should stop it (nor the one it sends itself when the app dies) | the mask is cleared in the child before `exec` |
| A quit requested from a main-queue block waits inside that block | the "quit now" answer, queued behind it, never runs: the app hangs after stopping the server | the quit is requested through the run loop instead |
| `window.open` returns null when the address goes to the default browser | the Google Calendar button reports a blocked tab | a small page script reports the tab as opened |

Tried by hand with v0.3.1 in the TSK-009.9 run ([e2e-checklist.md](e2e-checklist.md)), as the check cannot click
inside the window: the confirm and prompt sheets (sheets on the window), the microphone (the first recording asks
twice, WebKit's prompt for 127.0.0.1 and macOS's for Shogai, then never again; it saves an `.m4a`), links and Google
Calendar opening in the default browser, the CSV download into `~/Downloads`, and dropping a HEIC photo from Finder
or picking it in the Open panel. The window was also seen working on a copy of 8 people's folders.

The app's Rust crates (203, as built for arm64 macOS) are listed with their licences in
`Resources/licenses/native/desktop/crates.txt`, each crate's own licence files beside it. All are MIT, Apache-2.0,
Zlib, Unicode-3.0 or similar, except five MPL-2.0 crates (CSS parsing used by Tauri's HTML handling, unmodified; the
MPL asks for the notice and a pointer to the source, both there). The 12 crates whose packages have no licence file
get a NOTICE with their licence, authors and source, and the standard texts are in `native/rust-standard/`. The
build fails if a crate is GPL or LGPL only.

The app is now 199 MB (the executable 10.5 MB).

## Data folder, import and Gemini key (TSK-009.4)

```
~/Library/Application Support/Shogai/     mode 700, created by the app
  data/        the Markdown database, mode 700, unless another folder is chosen (SHOGAI_DATA_DIR overrides both)
  data-folder.txt   the path of the folder chosen with File ▸ Change Data Folder…, only once one is
  backups/     <UTC time>-before-import.tar.gz, mode 600 (SHOGAI_BACKUP_PATH overrides)
```

- **Outside the app**, so replacing or reinstalling `Shogai.app` leaves it alone. Time Machine backs up
  `~/Library/Application Support`; `data/.cache` (image previews, rebuilt on demand) is left out of the app's own
  backups and imports. Nothing in it is synced to iCloud, unlike `~/Documents`.
- **One server per data folder.** The app's server holds `data/.shogai.lock` (an `flock`) while it runs; an import and
  a second copy of the app on the same folder are refused. From source, servers take no lock: running `local.sh`
  beside Docker on the same `data/` still works as before.
- **File ▸ Import Data Folder…** asks for a folder (a source checkout or its `data/`; anything without `people/` is
  refused), says how many people come in and how many are replaced, and on Import stops the server, runs
  `python -m shogai import FOLDER`, starts the server again and reports. The window says "Importing your data…"
  meanwhile. The import (`backend/shogai/datafolder.py`):
  1. refuses the app's own folder, a folder inside it, and a backups folder inside the source;
  2. checks free space (copy plus backup, when on the same disk) before changing anything;
  3. archives the current data, if it has any file, and reads the archive back (every name and size);
  4. copies the folder beside the data folder and compares every file with its original (size and SHA-256, links by
     target);
  5. swaps the copy in with one rename and deletes the replaced folder, which the archive holds.

  A failure at any step leaves the data as it was. Archives have `scripts/docker.sh`'s names and layout, so
  `./scripts/docker.sh restore` reads them. With this repository's `data/` (223 people, 1,713 files, 350 MB) the
  import took 4 s; a backup of a folder that size takes 13 s (342 MB: photos and videos do not compress).
  `python -m shogai backup` makes one by hand. **File ▸ Show Data in Finder** opens the folder.
- **File ▸ Change Data Folder…** keeps the data somewhere else (`desktop/src/data_folder.rs`). *Change folder…* on the
  Settings page, which shows the path, is the same: the page opens the address `shogai:change-folder`, and the window
  takes that as the menu item instead of going there. What it does depends on the folder picked, and the sheet says
  which before anything happens:

  | Picked | Result |
  |---|---|
  | an empty folder | the data is copied into it |
  | a folder with other things in it | the data is copied into a new folder `Shogai` in it |
  | a Shōgai data folder (or the folder with its `data/` or `Shogai/` in it) | it is used as it is; nothing is copied |

  The copy (`python -m shogai copy FOLDER`) runs with the server stopped, checks free space, and compares every file
  with its original, as the import does. The old folder is never changed or deleted: it still holds personal data, so
  delete it by hand once the new one is checked. Backups and the model stay in Application Support.
  - **Not while files are being added:** the server says so in `GET /api/health` (`busy`: an upload on Consume, a folder
    being sorted, a running job), and the app then shows a message instead of the picker. It looks again when you
    confirm, and does the same for File ▸ Import Data Folder…, which stops the server too.
  - **A chosen folder that is not there** (its disk is not connected, it was moved) stops the start with a message.
    The app neither creates an empty database there nor goes back to the old folder.
  - **Going back:** the picker opens at `Application Support/Shogai` once a folder is chosen; pick `data` there. It
    holds the data from before the change: to bring the newer data back too, then import the other folder.
  - A folder that iCloud Drive or Dropbox syncs gets a copy of everything; the sheet says so.
  - The Ubuntu app has the same menu item; its own folder is `~/.local/share/shogai`.
  - From source, `cd backend && uv run python -m shogai copy FOLDER`, then set `SHOGAI_DATA_DIR`.
- **Gemini key.** From source it stays `GEMINI_API_KEY` in `backend/.env`. The app has no `.env`, and the data folder
  is the wrong place for a key (backups and imports copy it), so the Models page shows a key field in the app, and the
  key goes to the login keychain (service `Shogai`, account `GEMINI_API_KEY`, label "Shōgai: Gemini API key"). It
  applies at once, no restart; Remove takes it out again. The page shows only the key's last four characters.
  - The keychain is reached through `/usr/bin/security`, so the item belongs to that Apple program: the app reads it
    back without a prompt, whatever its own signature (it changes with every ad hoc build). The key is never on a
    command line, where other programs of the user could read it: `security -i` takes the command on standard input,
    and only keys of letters, digits and `-_.` (20 to 256 of them) are accepted.
  - `security -i` reports a write's success even when it went elsewhere, so a key counts as saved only once it reads
    back. (Found while testing: `security -i` ignores a keychain path given at the end of the command and writes to
    the default keychain.)
  - The keychain belongs to the macOS user, not to `HOME`: the app check, which runs with an empty HOME, still reads
    the builder's keychain (and finds no Shōgai item). The check therefore does not write keys; the tests use a fake
    `security`.
  - Messages that pointed at `backend/.env` point at the Models page in the app.

Tried by hand in the TSK-009.9 run ([e2e-checklist.md](e2e-checklist.md)): the menu, the folder picker (a folder
without `people/` gets "Not a Shōgai data folder"), the sheet and the backup around the import, and removing and
saving a real key on the Models page (the keychain item goes and comes back; the log names no key).

Not yet tried by hand: the menu item, the picker and the sheets of File ▸ Change Data Folder… on a Mac (the copy and
the choice are covered by the check and the tests). In the Ubuntu app they were tried on a virtual screen (2026-12-26):
a copy into a used folder, a restart, a folder that is gone, and back to the default one.

## Model download (TSK-009.5)

A drag-to-Applications app has no install step, so the app downloads the local model **on first launch**:

```
~/Library/Application Support/Shogai/models/      SHOGAI_MODELS_DIR overrides (from source: ~/.cache/shogai/models)
  Qwen3.5-0.8B-Q4_K_M.gguf          533 MB
  Qwen3.5-0.8B-mmproj-F16.gguf      205 MB   the vision projector: the owner accepted about 1.1 GB of RAM for it
```

- **No new downloader** (owner, 2026-12-13): the backend runs `scripts/local-llm.sh download`, which fetches the files
  of the pinned commit with curl (`-C -` resumes a partial `.part` file), checks size and SHA256, and only then
  renames each file into place. The app's copy of the script needs `curl`, `shasum` and `stat` from macOS, not
  `python3` (only `ensure` does). `local-llm.sh files` lists the files with their sizes, so the backend
  (`backend/shogai/model_download.py`) follows the progress through the `.part` sizes without a second copy of the
  pins. The download runs in a process group of its own: Pause, quitting the app or a server stop end curl too, and
  the next download resumes.
- **Setup screen.** While the model is missing, the app's UI (`ModelSetup`) shows a screen over the app that starts
  the download at once, with progress. "Continue in the background" hides it and resumes an unfinished download at
  each launch; "Skip: use Gemini only" stops and leaves it. Either choice is remembered in the window's
  `localStorage`, and the screen never opens by itself after launch.
- **When it fails** (no connection, disk full, a wrong SHA256: the script deletes that file), the screen and the
  Models page say why and offer Retry, which continues where it stopped; the app works without the model. The Models
  page shows Download / Resume / Retry or Pause with progress, Start stays off until the files are there, and jobs
  set to Local say "isn't downloaded yet". A job that runs on the missing model fails with a message pointing to the
  Models page. A download first checks free space (what is missing plus 200 MB), and offline mode
  (`SHOGAI_OFFLINE=1`) refuses it.
- **Then the model starts by itself** if a job uses it, as it does at launch. From source nothing changes for
  `local.sh` and `docker.sh` (`local-llm.sh ensure` still downloads as it starts); the Models page's Start now asks
  for the download first instead of downloading out of sight.
- `SHOGAI_LOCAL_LLM_MIRROR` points the script at a Hugging Face mirror; the files are still checked against the
  pinned SHA256, so a mirror can make a download fail but not change what runs.

Measured with the mirror on this Mac: the 738 MB came down and passed both checks in about 6 s, so a real first
launch is bound by the connection (about 1 min at 100 Mbit/s).

## DMG and release gate (TSK-009.6)

Without the Apple Developer account (owner, 2026-12-14: skip that part for now), TSK-009.6 covers what does not need
it:

- **DMG.** `./scripts/macos-app.sh dmg` writes `build/macos/Shogai-<version>-arm64.dmg`: `Shogai.app` and a link to
  `/Applications` to drag it onto, LZFSE-compressed (`hdiutil`, format ULFO, macOS 10.11 and later), verified, with
  its SHA256 beside it. It is signed only with a Developer ID: unsigned while the app is ad hoc (see Gatekeeper
  below), which the check makes sure of. 198 MB of app make a 59 MB DMG. It is built with
  `hdiutil`, not Tauri's bundler: the app is assembled by `scripts/macos-app.sh` (Tauri's bundler would have to hold
  the Python tree), and Tauri's DMG step lays out the window through Finder AppleScript, which is unreliable in a
  script. A styled window (background, icon positions) can come later.
- **Release gate.** `./scripts/release.sh` refuses uncommitted changes (`--allow-dirty` to try it anyway), then runs
  the backend's pytest, the UI's `npm test`, heic2png's and the app window's `cargo test`, and
  `SHOGAI_CHECK_ALL=1 ./scripts/macos-app.sh dmg`. Only if every step passes does it copy the DMG and its SHA256 to
  `build/release`. It publishes nothing, but saves the commit on GitHub as the tag `v<VERSION>`, from which the Ubuntu
  package of that version is built too; if Ubuntu was first, it builds Ubuntu's commit
  ([README](../README.md#one-version-one-commit)). Needs Node 22.18 or later (the UI tests run `.ts` files),
  the local model downloaded (the check serves it to the app) and about 1.5 GB of free disk. A build counts as
  uncommitted ("-dirty" in the app) when a tracked file changed, or an untracked one sits where the build reads
  (`backend`, `frontend`, `desktop`, `heic2png`, `scripts`, `VERSION`); other untracked files, such as notes, don't.
- **Publishing.** `./scripts/publish-release.sh` puts the DMG from `build/release` on the repository's GitHub
  Releases page as release `v<VERSION>`, with the DMG and its SHA256 as downloads. Its notes say how to install,
  how to get past Gatekeeper while the app is signed ad hoc (left out once it is signed with a Developer ID), and
  how to check the SHA256; GitHub appends the changes since the last release. It opens the DMG and refuses:
  - a DMG that doesn't match its SHA256;
  - an app whose version disagrees with `VERSION`;
  - an app built with uncommitted changes;
  - an app built from a commit that isn't on GitHub's `main`, or isn't the one the tag `v<VERSION>` is at;
  - an app that doesn't trust this Mac's update key, or a Mac without the key (see "Updates");
  - a version that already has a release.

  `--dry-run` checks all of that and shows the release and its notes; `--draft` saves it unpublished;
  `--prerelease` marks it (a version with a hyphen, such as `1.0.0-beta.1`, always is); `--notes FILE` adds what's
  new above the install notes, and the app shows it before it updates. Needs `gh`, signed in with write access to
  the repository.
- **Python pinned.** The app's Python is python-build-standalone `20260510`, CPython 3.13.13
  (`install_only_stripped`), downloaded once into `build/python` and checked against the SHA256 from that release's
  `SHA256SUMS`, whatever uv has installed (before: whichever 3.13 uv had, 3.13.5 on this Mac). This build's
  `python3` has the interpreter linked in, so `libpython3.13.dylib` (17 MB) is left out, with Tcl/Tk's libraries:
  the app stays at 198 MB.
- **Python's licences.** The same release's full archive (`pgo+lto-full`, 58 MB, also pinned; read with `zstd`)
  gives the licence texts of the libraries linked into Python: `licenses/python/` holds CPython's and those of the
  modules the app ships (OpenSSL, SQLite, libffi, xz, bzip2, mpdecimal, expat, libedit, ncurses, libuuid, zlib),
  with a README saying which module uses which. The build names `LICENSE.zlib-ng.txt` for `zlib` but its archive
  lacks that file; the README lists it as missing.

On this Mac (1.2 GB free disk) the gate passed every test suite and every check of the app from the DMG except the
model download, which needs 997 MB free beside the check's copies, so the gate stopped there as it should.

**Gatekeeper.** `spctl` rejects the ad hoc app, as expected. A DMG downloaded by a beta user is quarantined: macOS 15
refuses to open the app until they allow it in System Settings ▸ Privacy & Security ▸ Open Anyway. Developer ID
signing and notarization remove that step. The DMG itself must then be unsigned: v0.3.1's DMG was signed ad hoc, and
macOS 15 assessed it when a downloaded copy was opened, refused it ("Apple could not verify…", Done / Move to Trash)
and offered no Open Anyway for it; one click on Move to Trash deleted the download (TSK-009.9). An unsigned DMG
opens without a prompt and leaves the check to the app, which Open Anyway allows. Each copy of the app installed from
a browser's download needs Open Anyway again; one the app installs itself (below) doesn't.

## Updates

A new version comes out about once a week. By hand each one costs a download, a drag to Applications and Open Anyway,
so the app offers it, downloads it and puts it in place itself. The first version that can do that still has to be
installed by hand.

**For the user.** The sidebar shows *Update to 0.4.0*. It opens what's new and *Download the update*; once that is
done, *Restart now*, or *Later*: then the new version goes in when they quit. *Settings ▸ Updates* has the switch for
the daily look and *Check now*; so does the menu, Shōgai ▸ Check for Updates…. Nothing is downloaded, and the app never
restarts, unless they ask. After an update the sidebar has *What's new in 0.4.0* until they open it.

**How it works.**

1. `scripts/publish-release.sh` puts a third file on the release, `update.json`: version, notes, and the DMG's address,
   size and SHA256, signed with the developer's Ed25519 key. GitHub serves the newest release's at
   `releases/latest/download/update.json`; drafts and pre-releases are never "latest", so no app offers them.
2. The backend (`backend/shogai/updates.py`) reads that address 20 s after launch if the last look was a day ago or
   more, then once a day. It ignores a file that none of the keys in `update_keys.txt` signed, and a version that isn't
   newer than its own. The app is signed ad hoc, which says nothing about who made it, so this signature is what tells
   a real update from a fake one, also if the GitHub account were taken over.
3. On *Download* it fetches the DMG into `~/Library/Application Support/Shogai/updates` (a cut or stopped download
   continues where it was), compares its SHA256, copies the app out and checks its bundle id, version and code
   signature. A download by the app carries no quarantine flag, so macOS doesn't ask for Open Anyway.
4. The shell (`desktop/src/update.rs`) stops the server as a quit does (running jobs finish first), checks the
   signature once more and exchanges the two apps in one step (`renamex_np` with `RENAME_SWAP`): there is a whole app
   in place at every moment. It opens the new version with the settings the old one had. The data folder isn't touched.
5. The old version stays in `updates/previous` until the new one's server has answered. If it doesn't, the window
   offers *Go Back*, and that version isn't offered again.

| When | Then |
|---|---|
| GitHub can't be reached | the daily look tries again 15 minutes later, silently; *Check now* and a download say so |
| The download doesn't match, or isn't what was announced | it is deleted, and the user can try again |
| The app can't replace itself: another user installed it, it runs from the DMG or a temporary copy (App Translocation), it is on another disk, or macOS refuses | the same dialog opens the checked DMG and says how to drag it to Applications |
| The new version needs a later macOS (`LSMinimumSystemVersion`) | *Settings* says which; the sidebar doesn't nag |
| A release is withdrawn (deleted, or an older one marked latest) before the user restarts | the downloaded version is deleted at the next look |

**The key.** `./scripts/update-key.sh create` makes it once: the private half goes into the developer's login keychain,
the public half into `backend/shogai/update_keys.txt`, to be committed. Whoever has the private half can put code on
every user's Mac. If it is lost, installed apps can't be updated any more, only reinstalled by hand, so keep a copy
somewhere safe (`export`). To change keys, first publish a version that lists both, signed with the old one. A build
without a key has updates off; `release.sh` and `publish-release.sh` refuse it.

**A release, each week:** raise `VERSION`, write what's new in a Markdown file, merge to `main`, `./scripts/release.sh`,
then `./scripts/publish-release.sh --notes FILE`. For Ubuntu: `./scripts/release.sh` there, then
`./scripts/publish-ubuntu.sh`.

**What later versions must keep**, because older ones read it: `update.json` at that address, in this envelope, and
signed with a key they know; `Shogai.app` at the top of the DMG; the bundle id `app.shogai.Shogai`; the version in both
`Info.plist` and `Contents/Resources/app/VERSION`. A new version should also leave data the one before it can read, or
*Go Back* ends in a broken app: no backup is made before an update, as with a reinstall by hand.

**Checked** (2026-12-24, macOS 15.3): `macos-app.sh check` runs the whole way, with the app opened as the Finder opens
it, a DMG made as the release's is, and a throwaway key: *Restart now*, quitting, and a version that can't start (it
goes back without asking there, as nobody can answer). macOS logged no permission request for the disk image or for the
exchange of the apps. The refusals (wrong key, altered file, wrong version, broken signature, cut connection) are in
`backend/tests/test_updates.py`. The same day the release gate's app was also updated in its own window, with the real
key and a stand-in for GitHub: stopping and continuing the download, losing the connection, jobs that still run, *What's
new*, and *Go Back* ([e2e-checklist.md](e2e-checklist.md), section R).
**Not checked yet:** a copy downloaded in a browser, allowed with Open Anyway and updated in `/Applications`, from one
real GitHub release to the next (R11).

**Known limit:** macOS remembers the microphone permission for one exact build of an app signed ad hoc, so it asks
again after each update, when the user next records. A Developer ID ends that.

## Privacy and offline (TSK-009.8)

`./scripts/privacy-check.sh [Shogai.app]` (run by `macos-app.sh check`, so by the release gate) starts the app
offline: `SHOGAI_OFFLINE=1`, every job on the local model, a fresh HOME, the window hidden. It runs a full session
through the API with made-up details planted in it: a person, a note with a phone number and an e-mail address, a
link, a photo with GPS, a broken HEIC photo, a voice memo and an advisor question. Run 2026-12-14 (3 min 18 s):

- **No outbound connection.** `nettop -t external` (no root needed) records, every second, each process's
  connections to anything but this Mac. `ps` every 0.2 s gives the app's process tree (the app, its Python server,
  `llama-server`, `heic2png`); the window's WebKit networking process is the new one that holds the app's WebKit
  cache open. None of them connected out, while nettop saw 31 other processes on the Mac do so. nettop lists a
  connection only while it is open, so a quick request is caught by its process's external byte count instead: a
  copy of the check that connected the relay client to `https://example.com` failed, naming the Python server and
  the address. DNS lookups go through `mDNSResponder` and are not counted; the connection that follows one is.
- **127.0.0.1 only.** The server and `llama-server` listen on 127.0.0.1, the app on nothing; the public page is off.
- **What ran where.** The note, the photo and the chat ran on the local model. The voice memo and the link, which
  only Gemini reads, were refused before anything was sent. The profile merge failed in both runs because the 0.8B
  model's answer ran past 3,000 tokens: a quality issue for the local model, not a privacy one.
- **No personal data outside the data folder.** Every planted detail was searched for, in UTF-8 and UTF-16, in:
  - everything the app wrote outside its data folder (its log, temporary files, WebKit's cache and storage for the
    app);
  - the logs inside the data folder (`local-llm.log`, `token_usage.csv`);
  - macOS's log of the app's processes (about 670 entries a run; macOS shows the variable parts of its own entries as
    `<private>`);
  - crash reports (a crash during the session fails the check).

  None were found. A build from before the fixes below fails this check: it logs the broken photo's name.

Once a day the app asks GitHub for the newest version (see "Updates"; *Settings* turns it off). That request holds the
app's own version and nothing about the user. Offline mode turns updates off.

Feedback (TSK-009.10) is the one thing the app sends by itself, and only once the user allows it: quick-form answers
and weekly counts of pages by route template, AI jobs and model calls, to the developer's feedback service on Google
Cloud (`feedback/`). The backend sends them; the UI's Content-Security-Policy is unchanged. A fresh install has not
been asked (consent `null`): `macos-app.sh check` runs it against a stand-in feedback service on this Mac that writes
down every request, checks that `GET /api/feedback` says `"consent":null`, that a rating is refused (409) and a page
is not counted, and that the stand-in received nothing, the sender's run at launch included. Offline mode turns
feedback off, which this check confirms (`/api/feedback` answers 404).

Found and fixed:

| Found | Fix |
|---|---|
| WebKit kept copies of photos the window showed in `~/Library/Caches/app.shogai.Shogai`, under URLs that name the person (2 records from earlier use), out of reach of backups and deletion | every `/api` answer is sent with `Cache-Control: no-store` |
| Log lines named people. The backend: a HEIC that failed to convert (its file name, and heic2png's message with the path `people/<slug>/media/…`), a profile that failed to link (its slug), a failed preview. The app: a download's file name, and after a reload the page's path (`/people/<slug>`) | these lines give no file name or path: the folder a download went to, the server a page came from |
| An exception's message can quote what failed: a line of a note, a model's answer, a name | the app's log (`SHOGAI_DESKTOP`) shows each traceback with its frames and exception types, and each message only as its length. Exceptions nothing catches go the same way |
| A remote image in a note (a tracking pixel, a photo linked from the web) would load each time its profile is opened, offline mode or not | the UI page's Content-Security-Policy lets it load only from its own server (and the `data:` and `blob:` URLs it makes itself); links still open in the browser. Checked in a browser on every page: nothing was refused but a test image and a fetch from example.com |

Checked, nothing to change:
- **Crash reports** (`~/Library/Logs/DiagnosticReports/*.ips`) hold the program's path, its stack frames and the
  libraries it loaded: no memory, arguments or environment.
- **The Gemini key** never appears in the app's arguments: it reaches `security` on its standard input. A test checks
  that saving and removing it never logs it.
- **Other logs:** `llama-server` logs timings and token counts, not prompts. `token_usage.csv` holds counts and
  error messages; the import report gives counts and folders.
- **Preferences:** the app's preference file holds only where the folder panel last opened.

Left as they are:
- **Saved chats** are in WebKit's storage, `~/Library/WebKit/app.shogai.Shogai`, outside the data folder (below).
- **WebKit ignores HOME.** It keeps the window's cache and storage in the user's own `~/Library`, even when the app
  is started with another HOME. Checks therefore leave cache records of the UI's files there, and the privacy check
  scans there for the files its session wrote.
- **No offline switch in the app.** `SHOGAI_OFFLINE` reaches the app only through the environment:
  `open --env SHOGAI_OFFLINE=1 /Applications/Shogai.app`. Without a Gemini key nothing goes to Gemini anyway.
  Offline mode leaves a connected relay running, as the README says.

## Not in the bundle yet

| Item | Subtask |
|---|---|
| Confirm the data location (`~/Library/Application Support/Shogai/data`) and whether beta users bring their own Gemini key or run local-only | owner |
| Pruning old backups (each import adds one; `scripts/docker.sh` keeps 20) | open |
| A switch to turn the public profile (About me, the public page) on in the app: off for now (`SHOGAI_PUBLIC_PROFILE=off`) | open |
| Developer ID signing (`SHOGAI_SIGN_IDENTITY`; the hardened runtime and the microphone entitlement come with it) and notarization (`notarytool`, then stapling the DMG): need the Apple Developer account. Whether Python needs entitlements under the hardened runtime is checked then. Bundle id `app.shogai.Shogai` is a placeholder, and changing it later loses what WebKit keeps for the window (saved chats) | TSK-009.6, account |
| zlib-ng's licence text, named by python-build-standalone but missing from its archive | open |
| A switch for offline mode in the app (today `open --env SHOGAI_OFFLINE=1 /Applications/Shogai.app`); its "Offline mode is on" message still points to `backend/.env` | open |
| Saved chats live in WebKit's storage (`~/Library/WebKit/app.shogai.Shogai`), outside the data folder: not in backups or imports, and not deleted with a person | open |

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
(982 MB at 8k). Without the projector Qwen3.5-0.8B fits at every size up to 16k. The owner accepted going over the
budget for vision (2026-12-14): the app downloads and loads the projector, and the Models page lists each size's RAM
without a budget warning. `SHOGAI_LOCAL_LLM_VISION=off` still leaves it out.

Every bench case passes at every size, the tool call and thinking cases included (VisionPsy2-850M failed both). The
app's advisor prompt still gets the right tool in 2 of 6 questions. On note analysis (TSK-002.2) Qwen3.5-0.8B scored
lower than VisionPsy2-850M: 18% of Gemini's facts against 31%, 1.4 out of 5 against 2.2.
