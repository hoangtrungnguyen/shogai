#!/usr/bin/env bash
# Local AI runtime (TSK-002.1): llama.cpp's llama-server on localhost, serving Qwen3.5-0.8B Q4_K_M
# through an OpenAI-compatible API at http://127.0.0.1:$SHOGAI_LOCAL_LLM_PORT/v1. Offline once the
# model is downloaded. Settings are capped so the whole process stays under 1 GB of RAM.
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
#   SHOGAI_LOCAL_LLM_MODEL    path to another GGUF to serve instead (no download), e.g. for benchmarks
#   SHOGAI_LOCAL_LLM_PORT     port (default 8095); the server listens on 127.0.0.1 only
#   SHOGAI_LOCAL_LLM_CTX      context window in tokens (default 8192); the KV cache grows with it
#   SHOGAI_LOCAL_LLM_REASONING  on | off (default off: faster, and structured JSON needs no thinking)
#   SHOGAI_LOCAL_LLM_THINK_BUDGET  most thinking tokens when a request turns thinking on (default 512)
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

MODE="${1:-serve}"
[ $# -gt 0 ] && shift
case "$MODE" in
  serve | download) ;;
  -h | --help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: serve, download)" ;;
esac

REPO="unsloth/Qwen3.5-0.8B-GGUF"
REVISION="6ab461498e2023f6e3c1baea90a8f0fe38ab64d0"  # pinned commit, so the file never changes under us
FILE="Qwen3.5-0.8B-Q4_K_M.gguf"
SIZE=532517120  # bytes; a partial download is resumed
SHA256="bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517"
MODELS_DIR="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}"
MODEL="$MODELS_DIR/$FILE"
PORT="${SHOGAI_LOCAL_LLM_PORT:-8095}"
CTX="${SHOGAI_LOCAL_LLM_CTX:-8192}"
REASONING="${SHOGAI_LOCAL_LLM_REASONING:-off}"
THINK_BUDGET="${SHOGAI_LOCAL_LLM_THINK_BUDGET:-512}"

file_size() { stat -f %z "$1" 2>/dev/null || stat -c %s "$1"; }
sha256() { { shasum -a 256 "$1" 2>/dev/null || sha256sum "$1"; } | cut -d' ' -f1; }

ALIAS=qwen3.5-0.8b
if [ -n "${SHOGAI_LOCAL_LLM_MODEL:-}" ]; then
  MODEL="$SHOGAI_LOCAL_LLM_MODEL"
  ALIAS="$(basename "$MODEL" .gguf)"
  [ -f "$MODEL" ] || die "SHOGAI_LOCAL_LLM_MODEL does not exist: $MODEL"
  [ "$MODE" = download ] && die "SHOGAI_LOCAL_LLM_MODEL is set: nothing to download"
elif [ ! -f "$MODEL" ] || [ "$(file_size "$MODEL")" != "$SIZE" ]; then
  mkdir -p "$MODELS_DIR"
  echo "Downloading $FILE (533 MB) from huggingface.co/$REPO ..."
  curl -fL --progress-bar --retry 3 -C - -o "$MODEL.part" "https://huggingface.co/$REPO/resolve/$REVISION/$FILE"
  [ "$(file_size "$MODEL.part")" = "$SIZE" ] || die "Download incomplete: $MODEL.part (run again to resume)"
  if [ "$(sha256 "$MODEL.part")" != "$SHA256" ]; then
    rm -f "$MODEL.part"
    die "Downloaded file has the wrong SHA256 and was deleted; run again"
  fi
  mv "$MODEL.part" "$MODEL"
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
exec llama-server \
  --model "$MODEL" \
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
