#!/usr/bin/env bash
# Local AI runtime: llama.cpp's llama-server on localhost, serving Qwen3.5-0.8B (Q4_K_M, unsloth's GGUF) with its
# vision projector, through an OpenAI-compatible API at http://127.0.0.1:$SHOGAI_LOCAL_LLM_PORT/v1.
# Offline once downloaded. Memory is capped below llama.cpp's defaults: 850 MB at 8k without the vision projector,
# 1082 MB with it (docs/macos-packaging.md). The model is the owner's pick for the packaged app (TSK-009,
# 2026-12-13), vision included although that is over 1 GB (2026-12-14); the backend uses it when SHOGAI_PROVIDER=local.
#
#   ./scripts/local-llm.sh            download the model if missing, then run the server (foreground)
#   ./scripts/local-llm.sh download   only download the model (the macOS app runs this from its setup screen)
#   ./scripts/local-llm.sh files      list what download fetches: "<bytes><TAB><path>" per file, nothing else
#   ./scripts/local-llm.sh serve ARGS  extra llama-server flags, e.g. --n-gpu-layers 0 (CPU only)
#   ./scripts/local-llm.sh ensure     start it in the background if a job is set to the local model and it isn't
#                                     running yet (used by local.sh and docker.sh); it keeps running afterwards
#   python3 scripts/local-llm-bench.py  measure RAM and tokens/sec of the running server
#
# Needs llama.cpp: brew install llama.cpp. The macOS app ships its own llama-server in bin/, used first.
#
# Environment (all optional):
#   SHOGAI_MODELS_DIR         where GGUF files live (default ~/.cache/shogai/models; never in data/)
#   SHOGAI_LOCAL_LLM_MIRROR   download from this Hugging Face mirror instead of https://huggingface.co (same paths);
#                             the files are still checked against the pinned sizes and SHA256
#   SHOGAI_LOCAL_LLM_FALLBACK  another such address, e.g. a computer that runs scripts/share-model.sh, for when the
#                             first one can't be reached or refuses; it continues where that one stopped
#   SHOGAI_LOCAL_LLM_VISION   on | off (default on: also load the 205 MB vision projector so photos work)
#   SHOGAI_LOCAL_LLM_MODEL    path to another GGUF to serve instead (no download, no vision), e.g. benchmarks
#   SHOGAI_LOCAL_LLM_PORT     port (default 8095); the server listens on 127.0.0.1 only
#   SHOGAI_LOCAL_LLM_CTX      context window in tokens (default 8192); the KV cache grows with it
#   SHOGAI_LOCAL_LLM_IMAGE_TOKENS  most tokens one image may take (default 1024); big photos are scaled down to fit
#   SHOGAI_LOCAL_LLM_REASONING  on | off (default off: faster, and structured JSON needs no thinking)
#   SHOGAI_LOCAL_LLM_THINK_BUDGET  most thinking tokens when a request turns thinking on (default 512)
#   SHOGAI_LOCAL_LLM_AUTOSTART  for ensure: auto (default: only when a job uses the local model) | on | off
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-serve}"
[ $# -gt 0 ] && shift
case "$MODE" in
  serve | download | ensure | files) ;;
  -h | --help) sed -n '2,31p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: serve, download, ensure, files)" ;;
esac

REPO="unsloth/Qwen3.5-0.8B-GGUF"
REVISION="6ab461498e2023f6e3c1baea90a8f0fe38ab64d0"  # pinned commit, so the files never change under us
# file-in-repo  size-in-bytes  sha256  [saved-as: the projector's name in the repo says nothing about the model]
MODEL_FILE=(Qwen3.5-0.8B-Q4_K_M.gguf 532517120 bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517)
MMPROJ_FILE=(mmproj-F16.gguf 204987232 56e4c6cfe73b0c82e3e82bc518d7591997e61d81f723fc41a586f4fa69ea2453
  Qwen3.5-0.8B-mmproj-F16.gguf)
MODELS_DIR="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}"
SOURCES=("${SHOGAI_LOCAL_LLM_MIRROR:-https://huggingface.co}")
[ -z "${SHOGAI_LOCAL_LLM_FALLBACK:-}" ] || SOURCES+=("$SHOGAI_LOCAL_LLM_FALLBACK")
VISION="${SHOGAI_LOCAL_LLM_VISION:-on}"
PORT="${SHOGAI_LOCAL_LLM_PORT:-8095}"
CTX="${SHOGAI_LOCAL_LLM_CTX:-8192}"
IMAGE_TOKENS="${SHOGAI_LOCAL_LLM_IMAGE_TOKENS:-1024}"
REASONING="${SHOGAI_LOCAL_LLM_REASONING:-off}"
THINK_BUDGET="${SHOGAI_LOCAL_LLM_THINK_BUDGET:-512}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# The macOS app's own llama-server (Contents/Resources/app/bin), else the one on PATH (Homebrew).
if [ -x "$ROOT/bin/llama-server" ]; then
  LLAMA_SERVER="$ROOT/bin/llama-server"
else
  LLAMA_SERVER="$(command -v llama-server || true)"
fi

# ---------------------------------------------------------------- ensure
# Does any job run on the local model (the Models page's choice, else backend/.env)? Prints "yes"/"no", the
# context size picked on the Models page ("-" if none), SHOGAI_LOCAL_LLM_AUTOSTART (backend/.env, else the shell) and
# the data folder (SHOGAI_DATA_DIR from the shell, which docker.sh sets to the host's folder, else backend/.env).
wanted() {
  python3 - "$ROOT/backend/.env" "$ROOT" <<'PY'
import json, os, sys

JOBS = ("text", "image", "synthesize", "advisor", "review", "library", "reply")
env = dict(os.environ)
try:  # backend/.env wins over the shell, as in the backend (load_dotenv with override=True)
    for line in open(sys.argv[1], encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip().removeprefix("export ").strip()] = value.split(" #")[0].strip().strip("'\"")
except OSError:
    pass
data = os.environ.get("SHOGAI_DATA_DIR") or env.get("SHOGAI_DATA_DIR") or "data"
data = os.path.join(sys.argv[2], os.path.expanduser(data))
try:
    saved = json.load(open(os.path.join(data, "settings", "models.json"), encoding="utf-8"))
except (OSError, ValueError):
    saved = {}
providers = saved.get("providers") or {}
default = (env.get("SHOGAI_PROVIDER") or "gemini").lower()
local = any((providers.get(j) or env.get(f"SHOGAI_PROVIDER_{j.upper()}") or default).lower() == "local" for j in JOBS)
context = (saved.get("local") or {}).get("context")
print("yes" if local else "no", context if isinstance(context, int) else "-",
      (env.get("SHOGAI_LOCAL_LLM_AUTOSTART") or "auto").lower(), data)
PY
}

ensure() {
  local data want context autostart log
  if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t > /dev/null 2>&1; then
    echo "Local model: already running on :$PORT"
    return 0
  fi
  read -r want context autostart data < <(wanted)
  case "$autostart" in auto | on) ;; off) return 0 ;; *) die "SHOGAI_LOCAL_LLM_AUTOSTART must be auto, on or off" ;; esac
  if [ "$autostart" = auto ] && [ "$want" != yes ]; then
    return 0  # no job uses it: don't take 1 GB of RAM
  fi
  if [ -z "$LLAMA_SERVER" ]; then
    echo "Local model: not started; llama.cpp is not installed (brew install llama.cpp)" >&2
    return 0
  fi
  [ "$context" = - ] || export SHOGAI_LOCAL_LLM_CTX="$context"  # the size picked on the Models page
  mkdir -p "$data/logs"
  log="$data/logs/local-llm.log"
  # A session of its own, so the caller's Ctrl-C (local.sh kills its process group) leaves it running,
  # like a start from the Models page. Stop it there, or: pkill -f 'llama-server --model'
  python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$ROOT/scripts/local-llm.sh" serve \
    < /dev/null > "$log" 2>&1 &
  echo "Local model: starting on http://127.0.0.1:$PORT (context ${SHOGAI_LOCAL_LLM_CTX:-$CTX}; log $log)"
}

if [ "$MODE" = ensure ]; then
  ensure
  exit 0
fi

# GNU stat first: it takes BSD's -f for "file system" and prints that, while BSD stat refuses -c and prints nothing.
file_size() { stat -c %s "$1" 2>/dev/null || stat -f %z "$1"; }
sha256() { { shasum -a 256 "$1" 2>/dev/null || sha256sum "$1"; } | cut -d' ' -f1; }

# local_name FILE SIZE SHA256 [SAVED_AS]: the name a file gets in MODELS_DIR.
local_name() { echo "${4:-$1}"; }

# fetch FILE SIZE SHA256 [SAVED_AS]: download into MODELS_DIR unless already there; resume a partial download. Asks
# each of SOURCES in turn: the bytes are the same everywhere, so one continues where the one before stopped. Exits with
# curl's status when none of them has it (backend/shogai/model_download.py puts that in words).
fetch() {
  local file="$1" size="$2" sum="$3" path="$MODELS_DIR/$(local_name "$@")" source code=1
  [ -f "$path" ] && [ "$(file_size "$path")" = "$size" ] && return 0
  mkdir -p "$MODELS_DIR"
  local progress=(--progress-bar)
  [ -t 2 ] || progress=(--silent --show-error)  # a log (the app) gets errors only; it follows the .part file's size
  for source in "${SOURCES[@]}"; do
    echo "Downloading $file ($((size / 1000000)) MB) from ${source#https://}/$REPO ..."
    code=0
    if [ ! -f "$path.part" ] || [ "$(file_size "$path.part")" != "$size" ]; then
      # A server that does not answer, or stalls, must not hold up the next one for long.
      curl -fL "${progress[@]}" --connect-timeout 20 --speed-limit 1000 --speed-time 30 --retry 3 -C - \
        -o "$path.part" "${source%/}/$REPO/resolve/$REVISION/$file" || code=$?
    fi
    [ "$code" != 23 ] || exit 23  # the disk is full: for every source
    [ "$code" = 0 ] || continue
    if [ "$(file_size "$path.part")" = "$size" ] && [ "$(sha256 "$path.part")" = "$sum" ]; then
      mv "$path.part" "$path"
      return 0
    fi
    rm -f "$path.part"
    code=1
    echo "Downloaded $file has the wrong SHA256 and was deleted; run again" >&2
  done
  exit "$code"
}

if [ "$MODE" = files ]; then
  [ -n "${SHOGAI_LOCAL_LLM_MODEL:-}" ] && exit 0  # serves a file of its own: nothing to download
  printf '%s\t%s\n' "${MODEL_FILE[1]}" "$MODELS_DIR/$(local_name "${MODEL_FILE[@]}")"
  [ "$VISION" != on ] || printf '%s\t%s\n' "${MMPROJ_FILE[1]}" "$MODELS_DIR/$(local_name "${MMPROJ_FILE[@]}")"
  exit 0
fi

ALIAS=qwen3.5-0.8b
MMPROJ_ARGS=()
if [ -n "${SHOGAI_LOCAL_LLM_MODEL:-}" ]; then
  MODEL="$SHOGAI_LOCAL_LLM_MODEL"
  ALIAS="$(basename "$MODEL" .gguf)"
  [ -f "$MODEL" ] || die "SHOGAI_LOCAL_LLM_MODEL does not exist: $MODEL"
  [ "$MODE" = download ] && die "SHOGAI_LOCAL_LLM_MODEL is set: nothing to download"
else
  fetch "${MODEL_FILE[@]}"
  MODEL="$MODELS_DIR/$(local_name "${MODEL_FILE[@]}")"
  if [ "$VISION" = on ]; then
    fetch "${MMPROJ_FILE[@]}"
    MMPROJ_ARGS=(--mmproj "$MODELS_DIR/$(local_name "${MMPROJ_FILE[@]}")" --image-max-tokens "$IMAGE_TOKENS")
  fi
fi
[ "$MODE" = download ] && { echo "Model ready: $MODEL"; exit 0; }

[ -n "$LLAMA_SERVER" ] || die "llama-server not found — install llama.cpp: brew install llama.cpp"
if command -v lsof >/dev/null && lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  die "Port $PORT is in use (the relay container takes 8090) — set SHOGAI_LOCAL_LLM_PORT to a free port"
fi

# Memory caps (llama.cpp defaults would take several GB):
#   --parallel 1        one slot, so one KV cache of CTX tokens
#   --cache-ram 0       no extra prompt cache in RAM (default is up to 8 GB)
#   --ctx-checkpoints 2 Qwen3.5 mixes linear-attention layers, whose state is checkpointed per slot;
#                       the default of 32 checkpoints costs memory for little gain here
#   -ub 256             smaller compute buffers during prompt processing
#   --no-mmproj-auto    never fetch a projector by itself; vision only as set above
#   --image-max-tokens  a 2048 px photo takes about 4,100 tokens and pushes the process past 1 GB
exec "$LLAMA_SERVER" \
  --model "$MODEL" \
  ${MMPROJ_ARGS[@]+"${MMPROJ_ARGS[@]}"} \
  --no-mmproj-auto \
  --alias "$ALIAS" \
  --host 127.0.0.1 --port "$PORT" \
  --ctx-size "$CTX" \
  --parallel 1 \
  --cache-ram 0 \
  --ctx-checkpoints 2 \
  --batch-size 512 --ubatch-size 256 \
  --flash-attn on \
  --reasoning "$REASONING" \
  --reasoning-budget "$THINK_BUDGET" \
  --no-webui \
  "$@"
