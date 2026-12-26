#!/usr/bin/env bash
# Share the local model from this computer, for Shōgai apps that can't download it from Hugging Face. It hands out the
# two model files and nothing else, at the paths Hugging Face uses; the app checks them against the same pinned SHA256,
# so a wrong or damaged copy is refused. Runs until you press Ctrl-C.
#
#   ./scripts/share-model.sh           for every computer on your network
#   ./scripts/share-model.sh local     for this computer only (127.0.0.1), e.g. behind a tunnel
#
# The app needs this computer's address, which the script prints. Either put it into the app when you build it:
#   SHOGAI_LOCAL_LLM_FALLBACK=http://192.168.1.20:8097 ./scripts/ubuntu-app.sh
# or start an installed app with it:
#   SHOGAI_LOCAL_LLM_FALLBACK=http://192.168.1.20:8097 shogai
# The address has to stay the same: give this computer a fixed one in your router.
#
# Environment (all optional):
#   SHOGAI_SHARE_PORT   port (default 8097)
#   SHOGAI_MODELS_DIR   where the model is (default ~/.cache/shogai/models); downloaded there first if missing
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

case "${1:-network}" in
  network) HOST=0.0.0.0 ;;
  local) HOST=127.0.0.1 ;;
  -h | --help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
  *) die "Unknown mode '$1' (use: network, local)" ;;
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${SHOGAI_SHARE_PORT:-8097}"
command -v python3 > /dev/null || die "python3 is needed to share the model."

"$ROOT/scripts/local-llm.sh" download  # checks each file as it downloads it; nothing to do if they are here
files=()
while IFS=$'\t' read -r _ path; do
  name="$(basename "$path")"
  [ "$name" = "${name%-mmproj-F16.gguf}" ] || name=mmproj-F16.gguf  # as Hugging Face names the vision part
  files+=("$name=$path")
done < <("$ROOT/scripts/local-llm.sh" files)

addresses=(127.0.0.1)
if [ "$HOST" = 0.0.0.0 ]; then
  read -r -a addresses <<< "$(hostname -I 2> /dev/null || ipconfig getifaddr en0 2> /dev/null || echo '<this computer>')"
fi
for address in "${addresses[@]}"; do
  case "$address" in *:*) ;; *) echo "Shōgai can download the model from http://$address:$PORT" ;; esac  # no IPv6
done
exec python3 -u "$ROOT/scripts/model-mirror.py" --host "$HOST" --port "$PORT" "${files[@]}"
