#!/usr/bin/env bash
# Release gate for the macOS app (TSK-009.6): every test suite, then the app built, packed into its DMG and checked
# from that DMG with every check (SHOGAI_CHECK_ALL=1). If all of it passes, the DMG and its SHA256 are copied to
# build/release. Nothing is uploaded, tagged or pushed: scripts/publish-release.sh does that.
#
#   ./scripts/release.sh                 from a checkout without uncommitted changes to tracked files
#   ./scripts/release.sh --allow-dirty   run the gate with uncommitted changes (the app's commit reads "-dirty");
#                                        nothing is copied to build/release
#
# Needs what scripts/macos-app.sh needs, Node 22.18 or later (the UI tests run TypeScript as it is), the UI's
# node_modules (npm ci in frontend/), the local model downloaded (./scripts/local-llm.sh download: the check serves it
# to the app) and about 1.5 GB of free disk for the check's own download.
#
# Not yet: Developer ID signing and notarization, which need the Apple Developer account. Until then the app is signed
# ad hoc, the DMG not at all, and a downloaded copy opens only after System Settings > Privacy & Security > Open Anyway.
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

ALLOW_DIRTY=0
case "${1:-}" in
  "") ;;
  --allow-dirty) ALLOW_DIRTY=1 ;;
  -h | --help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) die "Unknown option '$1' (use --allow-dirty)" ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
COMMIT="$(git -C "$ROOT" rev-parse --short HEAD)"
OUT="$ROOT/build/release"
LOG="$ROOT/build/release-gate.log"
DMG="$ROOT/build/macos/Shogai-$VERSION-arm64.dmg"

# Uncommitted: a tracked file changed, or an untracked one sits where the build reads (the app's rule for "-dirty").
if [ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ] || [ -n "$(git -C "$ROOT" \
  ls-files --others --exclude-standard -- backend frontend desktop heic2png scripts VERSION)" ]; then
  [ "$ALLOW_DIRTY" = 1 ] || die "Uncommitted changes: commit them (a release is built from a commit), or use --allow-dirty."
  COMMIT="$COMMIT-dirty"
fi
node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 18) ? 0 : 1)' \
  2> /dev/null || die "Node 22.18 or later is needed (found $(node --version 2> /dev/null || echo none)): the UI tests run .ts files."
[ -d "$ROOT/frontend/node_modules" ] || die "The UI's dependencies are missing: (cd frontend && npm ci)"
# Without a key in it the app could never update itself, and scripts/publish-release.sh refuses it.
grep -q '^[^#]' "$ROOT/backend/shogai/update_keys.txt" || [ "$ALLOW_DIRTY" = 1 ] \
  || die "The app has no update key yet: ./scripts/update-key.sh create, then commit backend/shogai/update_keys.txt."

mkdir -p "$ROOT/build"
: > "$LOG"
started=$SECONDS
echo "Release gate for Shōgai $VERSION ($COMMIT); full output in $LOG"

# step NAME DIR COMMAND...: run COMMAND in DIR, its output into the log; stop the gate at the first failure.
step() {
  local name="$1" dir="$2" start=$SECONDS
  shift 2
  printf '%-34s' "  $name"
  echo "=== $name: $*" >> "$LOG"
  if (cd "$dir" && "$@") >> "$LOG" 2>&1; then
    echo "passed ($((SECONDS - start)) s)"
  else
    echo "FAILED"
    echo "--- end of the log:" >&2
    tail -25 "$LOG" >&2
    die "The release gate failed at: $name"
  fi
}

step "Backend tests (pytest)" "$ROOT/backend" uv run pytest -q
step "UI tests (npm test)" "$ROOT/frontend" npm test
step "heic2png tests (cargo)" "$ROOT/heic2png" cargo test --quiet
step "App window tests (cargo)" "$ROOT/desktop" cargo test --quiet
step "App, DMG and its check" "$ROOT" env SHOGAI_CHECK_ALL=1 ./scripts/macos-app.sh dmg

grep -E '^(Built|The DMG|Gatekeeper)' "$LOG" | sed 's/^/  /'
if [ "$ALLOW_DIRTY" = 1 ] && [[ "$COMMIT" == *-dirty ]]; then
  echo "Gate passed in $((SECONDS - started)) s, with uncommitted changes: nothing copied to $OUT."
  exit 0
fi
mkdir -p "$OUT"
cp "$DMG" "$DMG.sha256" "$OUT/"
echo "Gate passed in $((SECONDS - started)) s: $OUT/$(basename "$DMG") ($COMMIT), SHA256 $(cut -d' ' -f1 "$DMG.sha256")"
echo "Publish it on GitHub's Releases page: ./scripts/publish-release.sh (--dry-run first shows what it would do)"
