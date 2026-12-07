#!/usr/bin/env bash
# Local AI runtime: llama.cpp's llama-server on localhost, serving VisionPsy2-850M (a Qwen3.5-0.8B fine-tune,
# Q4_K_M) with its vision projector, through an OpenAI-compatible API at http://127.0.0.1:$SHOGAI_LOCAL_LLM_PORT/v1.
# Offline once downloaded. Settings are capped to keep the process under 1 GB of RAM. VisionPsy2 won the
# TSK-002.2 comparison (docs/local-model-comparison.md); the backend uses it when SHOGAI_PROVIDER=local.
#
#   ./scripts/local-llm.sh            download the model if missing, then run the server (foreground)
#   ./scripts/local-llm.sh download   only download the model
#   ./scripts/local-llm.sh serve ARGS  extra llama-server flags, e.g. --n-gpu-layers 0 (CPU only)
#   python3 scripts/local-llm-bench.py  measure RAM and tokens/sec of the running server
#
# Needs llama.cpp: brew install llama.cpp
#
# Environment (all optional):
#   SHOGAI_MODELS_DIR         where GGUF files live (default ~/.cache/shogai/models; never in data/)
#   SHOGAI_LOCAL_LLM_VISION   on | off (default on: also load the 114 MB vision projector so photos work)
#   SHOGAI_LOCAL_LLM_MODEL    path to another GGUF to serve instead (no download, no vision), e.g. benchmarks
#   SHOGAI_LOCAL_LLM_PORT     port (default 8095); the server listens on 127.0.0.1 only
#   SHOGAI_LOCAL_LLM_CTX      context window in tokens (default 8192); the KV cache grows with it
#   SHOGAI_LOCAL_LLM_IMAGE_TOKENS  most tokens one image may take (default 1024); big photos are scaled down to fit
#   SHOGAI_LOCAL_LLM_REASONING  on | off (default off: faster, and structured JSON needs no thinking)
#   SHOGAI_LOCAL_LLM_THINK_BUDGET  most thinking tokens when a request turns thinking on (default 512)
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-serve}"
[ $# -gt 0 ] && shift
case "$MODE" in
  serve | download) ;;
  -h | --help) sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: serve, download)" ;;
esac

REPO="qvac/VisionPsy2-850M-GGUF"
REVISION="3a168bfe746bed171d34199423356138ca6a761c"  # pinned commit, so the files never change under us
# file  size-in-bytes  sha256
MODEL_FILE=(VisionPsy2-850M-q4_k_m-imat.gguf 463741152 9f808ec89a2470e3af3d5ac77ad8ae4e580aceeab1a0842f4f71e8494ec3a401)
MMPROJ_FILE=(mmproj-VisionPsy2-850M-q8.gguf 113564288 fb80f1cd24bc14b359cc19e5507bcd27b002b52bf82efe9e2810fed435cbc5d8)
MODELS_DIR="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}"
VISION="${SHOGAI_LOCAL_LLM_VISION:-on}"
PORT="${SHOGAI_LOCAL_LLM_PORT:-8095}"
CTX="${SHOGAI_LOCAL_LLM_CTX:-8192}"
IMAGE_TOKENS="${SHOGAI_LOCAL_LLM_IMAGE_TOKENS:-1024}"
REASONING="${SHOGAI_LOCAL_LLM_REASONING:-off}"
THINK_BUDGET="${SHOGAI_LOCAL_LLM_THINK_BUDGET:-512}"

file_size() { stat -f %z "$1" 2>/dev/null || stat -c %s "$1"; }
sha256() { { shasum -a 256 "$1" 2>/dev/null || sha256sum "$1"; } | cut -d' ' -f1; }

# fetch FILE SIZE SHA256: download into MODELS_DIR unless already there; resume a partial download.
fetch() {
  local file="$1" size="$2" sum="$3" path="$MODELS_DIR/$1"
  [ -f "$path" ] && [ "$(file_size "$path")" = "$size" ] && return 0
  mkdir -p "$MODELS_DIR"
  echo "Downloading $file ($((size / 1000000)) MB) from huggingface.co/$REPO ..."
  curl -fL --progress-bar --retry 3 -C - -o "$path.part" "https://huggingface.co/$REPO/resolve/$REVISION/$file"
  [ "$(file_size "$path.part")" = "$size" ] || die "Download incomplete: $path.part (run again to resume)"
  if [ "$(sha256 "$path.part")" != "$sum" ]; then
    rm -f "$path.part"
    die "Downloaded $file has the wrong SHA256 and was deleted; run again"
  fi
  mv "$path.part" "$path"
}

ALIAS=visionpsy2-850m
MMPROJ_ARGS=()
if [ -n "${SHOGAI_LOCAL_LLM_MODEL:-}" ]; then
  MODEL="$SHOGAI_LOCAL_LLM_MODEL"
  ALIAS="$(basename "$MODEL" .gguf)"
  [ -f "$MODEL" ] || die "SHOGAI_LOCAL_LLM_MODEL does not exist: $MODEL"
  [ "$MODE" = download ] && die "SHOGAI_LOCAL_LLM_MODEL is set: nothing to download"
else
  fetch "${MODEL_FILE[@]}"
  MODEL="$MODELS_DIR/${MODEL_FILE[0]}"
  if [ "$VISION" = on ]; then
    fetch "${MMPROJ_FILE[@]}"
    MMPROJ_ARGS=(--mmproj "$MODELS_DIR/${MMPROJ_FILE[0]}" --image-max-tokens "$IMAGE_TOKENS")
  fi
fi
[ "$MODE" = download ] && { echo "Model ready: $MODEL"; exit 0; }

command -v llama-server >/dev/null || die "llama-server not found — install llama.cpp: brew install llama.cpp"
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
exec llama-server \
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
