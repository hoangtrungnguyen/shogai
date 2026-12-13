# macOS packaging: bundler spike

TSK-009.1 · run 2026-12-13 · Apple M4 (16 GB), macOS 15 (Darwin 24.3) · Shōgai 0.3.0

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
  Info.plist                       version from VERSION, arm64, macOS 14+ (proposed)
  MacOS/shogai-server              stand-in launcher: python3 -I -B -m shogai (TSK-009.3 replaces it)
  Resources/python/                CPython 3.13 + site-packages from backend/uv.lock (no pip, Tk, tests)
    lib/python3.13/site-packages/shogai-app.pth   puts Resources/app/backend on sys.path
  Resources/app/                   the repository's layout, so config.py's PROJECT_DIR paths work unchanged
    backend/shogai/  frontend/dist/  scripts/local-llm.sh  VERSION
```

- `-I` ignores `PYTHON*` variables and the user's site-packages, so nothing installed on the Mac leaks in.
- `-B` with bytecode compiled at build time (`unchecked-hash`, valid whatever the file times become): a signed
  bundle must not be written to, and the check makes the copy read-only to prove it.
- The build fails if any binary links outside the bundle and the system, or if any file names the build Mac's
  folders. The first build found three such leaks, all fixed: uv stamps its install path into libpython's install
  name and into `_sysconfigdata`, console scripts carry `#!` lines with the build path, and bytecode records the
  path it was compiled from. Shipped to beta users, those would have carried the builder's user name.

## What the check proves

`./scripts/macos-app.sh check` copies the app elsewhere, makes it read-only and starts it with `env -i` (PATH
`/usr/bin:/bin:/usr/sbin:/sbin`, a fresh HOME and data folder, cwd in that HOME). It passes when:

1. `/api/health` answers (version 0.3.0 read from the bundle) and `/` serves the UI;
2. the process listens on `127.0.0.1:<port>` and nothing else (public page off);
3. `lsof` shows no file opened from Homebrew, `/usr/local`, a Python.org install, `~/.local` (uv), `~/.cache` or
   the repository;
4. no file in the app changed.

This stands in for a Mac without Homebrew, Python, uv or Node. The clean macOS user account test is TSK-009.9.

## Not in the bundle yet

| Item | Subtask |
|---|---|
| `heic2png` + libheif, `llama-server` without Homebrew; licences | TSK-009.2 |
| Launcher: compiled executable (a script cannot take the hardened runtime), start on 127.0.0.1, open the UI, quit cleanly within `SHOGAI_SHUTDOWN_GRACE`. Decide: default browser (the browser asks for the microphone, as today) or an app window (then the app needs `NSMicrophoneUsageDescription`) | TSK-009.3 |
| Data folder outside the app (`SHOGAI_DATA_DIR`; today `data/` relative to the app) and the Gemini key without `backend/.env` | TSK-009.4 |
| Model download on first launch; `local-llm.sh ensure` needs `python3`, which a clean Mac lacks, so the app must use `serve` | TSK-009.5 |
| Signing every Mach-O with the hardened runtime, notarization, DMG; bundle id `app.shogai.Shogai` is a placeholder | TSK-009.6 |
| Pin the exact Python patch release (today: whatever 3.13 uv has, 3.13.5) | TSK-009.6 |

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
