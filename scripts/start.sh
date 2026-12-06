#!/usr/bin/env bash
# Single-server mode: build the UI once, then FastAPI serves UI + API on :8000 (public page on :8001).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[ -f backend/.env ] || { echo "Missing backend/.env — copy backend/.env.example and set GEMINI_API_KEY"; exit 1; }
[ -d frontend/node_modules ] || npm --prefix frontend install
npm --prefix frontend run build
# HEIC photos go to the AI model as PNG once the Rust converter is built (needs Rust and libheif).
CARGO="$(command -v cargo || echo "$HOME/.cargo/bin/cargo")"
[ -x "$CARGO" ] && { "$CARGO" build --quiet --release --manifest-path heic2png/Cargo.toml \
  || echo "heic2png did not build: HEIC photos are sent unconverted"; }
cd backend && uv sync --quiet && exec uv run shogai
