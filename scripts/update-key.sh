#!/usr/bin/env bash
# The key that signs the app's updates, on a Mac and on Ubuntu: an installed app takes only updates signed with it.
#
#   ./scripts/update-key.sh               does this computer have the key, and do the apps built here trust it?
#   ./scripts/update-key.sh create        make the key, once: the private half goes into the login keychain, the
#                                         public half into backend/shogai/update_keys.txt, to be committed
#   ./scripts/update-key.sh export FILE   write the private half to FILE, to keep a copy in a safe place
#   ./scripts/update-key.sh import FILE   take it from FILE, to publish from another Mac, or an Ubuntu package
#                                         (scripts/publish-ubuntu.sh; Ubuntu keeps it in the login keyring)
#
# Whoever has the private half can put code on every user's computer; if it is lost, no installed app can update itself any
# more. scripts/update-feed.py does the work; scripts/publish-release.sh signs every release with the key.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
case "${1:-}" in
  -h | --help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
esac
exec uv run --quiet --project "$ROOT/backend" python "$ROOT/scripts/update-feed.py" key "$@"
