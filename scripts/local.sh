#!/usr/bin/env bash
# Run Shōgai from source on this machine, next to the Docker deployment, without fighting it for ports.
#
#   ./scripts/local.sh           hot-reloading dev mode: API (uvicorn --reload) + Vite UI
#   ./scripts/local.sh serve     build the UI once; one server for UI + API
#
# Ports: the first free ones from SHOGAI_LOCAL_API_PORT (default 8000) and SHOGAI_LOCAL_UI_PORT
# (default 5173) upwards, skipping every port in use and every port a Docker container publishes —
# also those of a stopped container — so a later `./scripts/docker.sh` deploy still gets its own.
#
# Data: the same data folder as Docker (SHOGAI_DATA_DIR, default ./data). While the Docker container
# runs, this copy leaves the relay sync and the public page to it (SHOGAI_RELAY_POLL=0,
# SHOGAI_PUBLIC_PORT=0), so requests are not synced twice and the public port stays Docker's.
#
# Local AI model: if a job is set to it (Models page, or SHOGAI_PROVIDER*=local in backend/.env) and it isn't
# running, it is started in the background (./scripts/local-llm.sh ensure). It keeps running after Ctrl-C, shared
# with Docker; stop it on the Models page. SHOGAI_LOCAL_LLM_AUTOSTART=off never starts it, =on always does.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

die() { echo "$*" >&2; exit 1; }

MODE="${1:-dev}"
case "$MODE" in
  dev | serve) ;;
  -h | --help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown mode '$MODE' (use: dev, serve)" ;;
esac

[ -f backend/.env ] || die "Missing backend/.env — copy backend/.env.example and set GEMINI_API_KEY"
for key in SHOGAI_PORT SHOGAI_PUBLIC_PORT SHOGAI_RELAY_POLL; do
  # backend/.env is loaded with override=True: a value there beats what this script sets.
  if grep -qE "^[[:space:]]*$key=" backend/.env; then
    echo "Note: backend/.env sets $key; it wins over this script's choice." >&2
  fi
done

# Ports published by Docker containers (running or stopped), e.g. "127.0.0.1:8080->8000/tcp" -> 8080.
DOCKER_PORTS=""
DOCKER_RUNNING=""
if command -v docker > /dev/null 2>&1 && docker info > /dev/null 2>&1; then
  DOCKER_PORTS="$(docker ps -a --format '{{.Ports}}' | tr ',' '\n' | sed -n 's/.*:\([0-9][0-9]*\)->.*/\1/p' | sort -u | tr '\n' ' ')"
  DOCKER_RUNNING="$(docker compose ps -q --status running shogai 2>/dev/null || true)"
fi

in_use() {
  case " $DOCKER_PORTS " in *" $1 "*) return 0 ;; esac
  lsof -nP -iTCP:"$1" -sTCP:LISTEN -t > /dev/null 2>&1
}

# First free port from $1 upwards, not in $2 (ports already picked).
free_port() {
  local port="$1"
  while in_use "$port" || case " $2 " in *" $port "*) true ;; *) false ;; esac; do
    port=$((port + 1))
    [ "$port" -lt 65535 ] || die "No free port found from $1 upwards."
  done
  echo "$port"
}

API_PORT="$(free_port "${SHOGAI_LOCAL_API_PORT:-8000}" "")"
UI_PORT="$(free_port "${SHOGAI_LOCAL_UI_PORT:-5173}" "$API_PORT")"

if [ -n "$DOCKER_RUNNING" ]; then
  export SHOGAI_RELAY_POLL=0 SHOGAI_PUBLIC_PORT=0
  BESIDE="beside the running Docker container (relay sync and public page left to it)"
else
  PUBLIC_PORT="$(free_port "${SHOGAI_PUBLIC_PORT:-8001}" "$API_PORT $UI_PORT")"
  export SHOGAI_PUBLIC_PORT="$PUBLIC_PORT"
  BESIDE="Docker is not running: public page on http://127.0.0.1:$PUBLIC_PORT"
fi

[ -d frontend/node_modules ] || npm --prefix frontend install
(cd backend && uv sync --quiet)
# HEIC photos go to the AI model as PNG once the Rust converter is built (needs Rust and libheif).
CARGO="$(command -v cargo || echo "$HOME/.cargo/bin/cargo")"
[ -x "$CARGO" ] && { "$CARGO" build --quiet --release --manifest-path heic2png/Cargo.toml \
  || echo "heic2png did not build: HEIC photos are sent unconverted"; }

./scripts/local-llm.sh ensure || echo "The local model did not start; jobs set to it will fail (see the Models page)."

trap 'kill 0' EXIT INT TERM

if [ "$MODE" = serve ]; then
  npm --prefix frontend run build
  echo "Shōgai (local) → http://127.0.0.1:$API_PORT — $BESIDE"
  uv run --project backend uvicorn shogai.main:app --app-dir backend --host 127.0.0.1 --port "$API_PORT" &
else
  uv run --project backend uvicorn shogai.main:app --app-dir backend --reload --reload-dir backend/shogai \
    --host 127.0.0.1 --port "$API_PORT" &
  SHOGAI_BACKEND_URL="http://127.0.0.1:$API_PORT" npm --prefix frontend run dev -- --port "$UI_PORT" --strictPort &
  echo "Shōgai (local dev) → http://localhost:$UI_PORT  (API :$API_PORT) — $BESIDE"
fi
wait
