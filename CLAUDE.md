# Shōgai · 生涯

Personal relation advisor. You feed it what you know about people (notes, photos, video, voice memos, papers, links);
Gemini turns each input into a cited source note and merges them into one Markdown profile per person
(`data/people/<slug>/profile.md`). A streaming chat advisor then answers questions about them.

- `backend/` — FastAPI app (`shogai`), Python ≥ 3.11, managed with uv. Gemini via `GEMINI_API_KEY` in `backend/.env`.
- `frontend/` — Vite + TypeScript UI.
- `relay/` — separate service where people with a key you gave them ask you questions; the app polls it.
- `backend/shogai/filing.py` — profile merging when it is set to the local model: code files the source notes' observations
  into the profile, no model rewrites it (Qwen3.5-0.8B looped or invented facts). `local_llm.session()` caps what the local
  model writes per consume or library scan (400,000 tokens); `loop_cut` stops it when it repeats itself.
- `backend/shogai/organize.py` — sorts a folder of loose files into people (Consume ▸ Sort a folder, `python -m shogai
  organize FOLDER NEW_FOLDER`): the model only says whom each file is about, from paths and first lines; code keeps an
  answer only when the file itself names that person and nobody else, and makes the folders. No observations, no links.
- `backend/shogai/outbound.py` — with `SHOGAI_OUTBOUND_CLIENT` set, reply drafts come from the user's own AI: it runs the
  `outbound-client` program of outbound-router (a separate project), with the prompt on standard input, never as an argument.
- `feedback/` — the developer's feedback service (FastAPI, Firestore, one image for two Cloud Run services: public
  ingest, private admin page). Apps send quick-form ratings and weekly usage counts to it only once their user allows it
  (`backend/shogai/feedback.py`, `SHOGAI_FEEDBACK_URL`, `off` removes it); `feedback_vocab.json` must equal its
  `vocab.json`. Project `shogai-feedback` in asia-southeast1 (`feedback/.gcp-project`); never gcloud's current project.
- `heic2png/` — Rust CLI (libheif) that turns HEIC photos into PNG before they go to the AI model; the scripts build
  it when Rust is installed (needs `brew install libheif`), the Dockerfile always does.
- `desktop/` — the macOS app's executable (Tauri): starts the bundled backend on 127.0.0.1:47800 (`SHOGAI_DESKTOP=1`; its local model on :47801),
  shows its UI in a WebKit window, stops it on quit; About me and the public page are off (`SHOGAI_PUBLIC_PROFILE=off`). Data in `~/Library/Application Support/Shogai/data`, or the folder
  chosen with File ▸ Change Data Folder… or on the Settings page (`python -m shogai copy`; saved in `…/Shogai/data-folder.txt`); File ▸
  Import Data Folder… runs `python -m shogai import` (backup first); the Gemini key is set on the Models page and kept
  in the keychain; the local model is downloaded on first launch (setup screen, retry on the Models page) into
  `…/Shogai/models` via `scripts/local-llm.sh download`. Updates itself from GitHub Releases: the backend finds and
  checks the new version (`shogai/updates.py`), the shell swaps the apps (`desktop/src/update.rs`). Built by
  `scripts/macos-native.sh`; see docs/macos-packaging.md. On Ubuntu the same program, from a .deb (`scripts/ubuntu-app.sh`,
  installed in `/opt/shogai`): `src/gtk.rs` in place of `src/appkit.rs`, `src/update_ubuntu.rs` in place of `src/update.rs`
  (updates: `shogai/updates_ubuntu.py`; `shogai/install_update.py` runs as root through pkexec and trusts nothing), data
  in `~/.local/share/shogai/data` (or the folder chosen as on the Mac), the Gemini key in the login keyring (`secret-tool`).
- `data/` — the Markdown database. Port 8000 has no login and holds all personal data; only 8001 (public page) may be exposed.
  With `SHOGAI_PUBLIC_ASK=on` (off by default) visitors there can ask an AI: `backend/shogai/public_ask.py` gives the
  model `data/public/` and no tools, within daily limits (counted in `data/public-ask.json`). Never give it anything else.

## Start

```bash
cp backend/.env.example backend/.env   # set GEMINI_API_KEY
./scripts/dev.sh                       # dev: UI http://localhost:5173, API :8000 (hot reload)
./scripts/start.sh                     # single server: UI + API on http://127.0.0.1:8000
./scripts/docker.sh                    # Docker deploy of the main branch (backs up data first)
./scripts/docker.sh push --dry-run     # GitHub's main as ghcr.io/<owner>/<repo>:<VERSION> (repo's Packages), checked
                                       # for the key, env files and personal data; without --dry-run it pushes
./scripts/local.sh                     # from source beside Docker: free ports, relay/public page left to Docker
                                       # (local.sh and docker.sh start the local model if a job uses it)
./scripts/local-llm.sh                 # local model (llama.cpp, Qwen3.5-0.8B + vision) on :8095; under 1 GB RAM only
                                       # with SHOGAI_LOCAL_LLM_VISION=off (about 1.1 GB with vision);
                                       # used for the jobs set by SHOGAI_PROVIDER=local / SHOGAI_PROVIDER_<JOB>=local
./scripts/macos-app.sh check           # macOS app (TSK-009, in progress): build build/macos/Shogai.app with its own
                                       # Python, heic2png, llama-server and Tauri window (scripts/macos-native.sh),
                                       # then run a copy with an empty environment and check it
./scripts/macos-app.sh dmg             # ... and build/macos/Shogai-<version>-arm64.dmg, checked from the DMG
./scripts/ubuntu-app.sh check          # Ubuntu app: build build/ubuntu/shogai_<version>_amd64.deb (Zig builds the C++ parts, from
                                       # the pins in scripts/macos-*.sh), then run it from the package on an Xvfb screen
./scripts/ubuntu-rehearsal.sh          # part of that check: on Canonical's clean Ubuntu in memory, install the package and let
                                       # it update itself, with the real apt, polkit and pkexec
./scripts/publish-ubuntu.sh --dry-run  # add the Ubuntu package and its signed update-ubuntu.json to release v<VERSION>, which
                                       # publish-release.sh made; --alone: a release without a Mac app, never marked latest
./scripts/share-model.sh               # share the local model's files with apps that can't reach Hugging Face; they find
                                       # this computer through SHOGAI_LOCAL_LLM_FALLBACK (set at build time or at start)
./scripts/privacy-check.sh             # offline session against build/macos/Shogai.app: no outbound connection,
                                       # 127.0.0.1 only, no planted personal detail in logs/caches (part of check)
./scripts/release.sh                   # release gate, on the Mac (DMG) and on Ubuntu (.deb): every test suite below, then the
                                       # app built and checked with every check; copies it to build/release (Mac: ad hoc
                                       # signed, no Apple account yet). One version = one commit: the first to pass saves its
                                       # commit as tag v<VERSION>, the other computer builds that one; versions may differ
./feedback/deploy-gcp.sh --dry-run    # the feedback service on Google Cloud (prints every command); without
                                       # --dry-run it creates/updates it (project, billing link, budget need the owner's OK)
./feedback/admin.sh                    # its private admin page through `gcloud run services proxy` (localhost:8092)
./scripts/publish-release.sh --dry-run # that DMG as GitHub release v<VERSION> (tag at its commit, which must be on
                                       # main; install notes) with the signed update.json installed apps read;
                                       # --notes FILE: what's new; without --dry-run it publishes, --draft for a draft
./scripts/update-key.sh                # the key that signs updates: private half in the login keychain, public half
                                       # in backend/shogai/update_keys.txt; create it once, before the first release
```

## Test

```bash
cd backend && uv run pytest   # offline, Gemini faked
cd frontend && npm test
cd feedback && uv run pytest  # the feedback service, against the Firestore emulator (gcloud starts it)
cd heic2png && cargo test
cd desktop && cargo test      # the app's link policy and data folder choice, on a Mac or Ubuntu (builds Tauri: minutes
                              # the first time)
```
