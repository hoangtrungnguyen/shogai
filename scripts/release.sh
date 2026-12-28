#!/usr/bin/env bash
# Release gate, the same command on the Mac and on Ubuntu (TSK-009.6): every test suite, then this computer's app built,
# packed (DMG or .deb) and checked from its package with every check (SHOGAI_CHECK_ALL=1). If all of it passes, the
# package and its SHA256 are copied to build/release. Nothing is published: scripts/publish-release.sh (Mac) and
# scripts/publish-ubuntu.sh do that.
#
#   ./scripts/release.sh                 from a commit on GitHub's main, without uncommitted changes to tracked files
#   ./scripts/release.sh --allow-dirty   only try the gate, on any commit and with uncommitted changes (the app's commit
#                                        reads "-dirty" then): nothing is saved or copied to build/release
#
# One version number is one commit, on both computers. The first gate that passes saves its commit on GitHub, as the tag
# v<VERSION>. From then on the other computer builds that version from that commit, whatever its checkout has by then:
# in a checkout of its own, build/release-source, so your branch and files are not touched. The two apps can be at
# different versions: raise VERSION and build it on one computer only. A fault found once the commit is saved: raise
# VERSION. (Or, if nothing of that version is published: git push origin --delete v<VERSION>, and build both again.)
#
# Needs what scripts/macos-app.sh or scripts/ubuntu-app.sh needs, permission to push to GitHub, Node 22.18 or later (the
# UI tests run TypeScript as it is), the UI's node_modules (npm ci in frontend/), the local model downloaded
# (./scripts/local-llm.sh download: the check serves it to the app) and about 1.5 GB of free disk for the check's own
# download; on Ubuntu also libheif-dev, for heic2png's tests. SHOGAI_CHECK_ALL=0 lets a check this computer can't run be
# skipped with a note.
#
# Not yet: Developer ID signing and notarization, which need the Apple Developer account. Until then the Mac app is signed
# ad hoc, the DMG not at all, and a downloaded copy opens only after System Settings > Privacy & Security > Open Anyway.
set -euo pipefail

die() { echo "$*" >&2; exit 1; }

TRY=0
case "${1:-}" in
  "") ;;
  --allow-dirty) TRY=1 ;;
  -h | --help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
  *) die "Unknown option '$1' (use --allow-dirty)" ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
TAG="v$VERSION"
HEAD="$(git -C "$ROOT" rev-parse HEAD)"
COMMIT="$(git -C "$ROOT" rev-parse --short HEAD)"
OUT="${SHOGAI_RELEASE_OUT:-$ROOT/build/release}"  # set below, for a build in build/release-source
LOG="$ROOT/build/release-gate.log"
case "$(uname -s)" in
  Darwin)
    SYSTEM="the Mac" PACKAGE="$ROOT/build/macos/Shogai-$VERSION-arm64.dmg"
    BUILD="macos-app.sh dmg" PUBLISH=publish-release.sh ;;
  Linux)
    SYSTEM="Ubuntu" PACKAGE="$ROOT/build/ubuntu/shogai_${VERSION}_amd64.deb"
    BUILD="ubuntu-app.sh check" PUBLISH=publish-ubuntu.sh ;;
  *) die "The apps are built on a Mac or on Ubuntu." ;;
esac

# Uncommitted: a tracked file changed, or an untracked one sits where the build reads (the app's rule for "-dirty").
if [ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ] || [ -n "$(git -C "$ROOT" \
  ls-files --others --exclude-standard -- backend frontend desktop heic2png scripts VERSION)" ]; then
  [ "$TRY" = 1 ] || die "Uncommitted changes: commit them (a release is built from a commit), or use --allow-dirty."
  COMMIT="$COMMIT-dirty"
fi

# saved_commit: the commit VERSION is built from, as GitHub knows it; nothing if no computer has built it yet.
saved_commit() {
  local refs
  refs="$(git -C "$ROOT" ls-remote origin "refs/tags/$TAG" "refs/tags/$TAG^{}")" \
    || die "GitHub can't be reached, so it can't be known which commit $VERSION is built from."
  tail -1 <<< "$refs" | cut -f1  # the last line is the commit, where the tag is an object of its own
}

# save_commit: tell the other computer to build VERSION from this commit. GitHub doesn't move a tag that is there, so
# when both computers finish at the same time with different commits, the second one is told no here.
save_commit() {
  local saved
  if ! git -C "$ROOT" push -q origin "$HEAD:refs/tags/$TAG" 2>> "$LOG"; then
    saved="$(saved_commit)"
    [ -n "$saved" ] || die "Could not save the commit of $VERSION on GitHub (see $LOG), so nothing is copied to $OUT."
    die "The other computer has built $VERSION meanwhile, from ${saved:0:7}, not from ${HEAD:0:7}." \
      "Run this again to build that commit, or raise VERSION."
  fi
  echo "Saved on GitHub: Shōgai $VERSION is commit ${HEAD:0:7} (tag $TAG). The other computer builds it from there."
}

SAVED=""
if [ "$TRY" = 0 ]; then
  SAVED="$(saved_commit)"
  # Published already? Said now rather than after the build; the publish scripts look again.
  if [ -n "$SAVED" ] && assets="$(cd "$ROOT" \
    && gh api "repos/{owner}/{repo}/releases/tags/$TAG" --jq '.assets[].name' 2> /dev/null)"; then
    case "$SYSTEM:$assets" in
      Ubuntu:*.deb*) die "Shōgai $VERSION for Ubuntu is published already: raise VERSION for a new build." ;;
      "the Mac:"*.dmg*) die "Shōgai $VERSION for the Mac is published already: raise VERSION for a new build." ;;
      "the Mac:"*) die "Release $TAG was published without a Mac app, and one can't be added: raise VERSION." \
        "The Mac app can skip a version." ;;
    esac
  fi

  if [ -n "$SAVED" ] && [ "$SAVED" != "$HEAD" ]; then
    SRC="$ROOT/build/release-source"
    git -C "$ROOT" fetch -q origin "refs/tags/$TAG"
    [ "$(git -C "$ROOT" show "$SAVED:VERSION" | tr -d '[:space:]')" = "$VERSION" ] \
      || die "Tag $TAG on GitHub is at ${SAVED:0:7}, which is another version: raise VERSION, or delete that tag."
    echo "GitHub has Shōgai $VERSION at commit ${SAVED:0:7} (tag $TAG); this checkout is at $COMMIT."
    echo "Building ${SAVED:0:7} in $SRC; this checkout stays as it is."
    git -C "$ROOT" worktree prune
    [ -e "$SRC/.git" ] || git -C "$ROOT" worktree add -q --detach "$SRC" "$SAVED"
    git -C "$SRC" checkout -q --detach "$SAVED"
    npm_config_update_notifier=false npm --prefix "$SRC/frontend" ci --no-audit --no-fund > /dev/null \
      || die "The UI's dependencies did not install in $SRC."
    exec env SHOGAI_RELEASE_OUT="$OUT" "$SRC/scripts/release.sh"
  fi

  if [ -z "$SAVED" ]; then
    git -C "$ROOT" fetch -q origin main
    git -C "$ROOT" merge-base --is-ancestor "$HEAD" origin/main \
      || die "Commit $COMMIT is not on GitHub's main: merge it and push first, or use --allow-dirty to only try the gate."
    git -C "$ROOT" push -q --dry-run origin "$HEAD:refs/tags/$TAG" \
      || die "This computer can't push to GitHub, where the commit of $VERSION is saved for the other one."
  fi
fi

node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 18) ? 0 : 1)' \
  2> /dev/null || die "Node 22.18 or later is needed (found $(node --version 2> /dev/null || echo none)): the UI tests run .ts files."
[ "$SYSTEM" != Ubuntu ] || pkg-config --exists 'libheif >= 1.17' \
  || die "libheif's headers are needed for heic2png's tests: sudo apt install libheif-dev"
[ -d "$ROOT/frontend/node_modules" ] || die "The UI's dependencies are missing: (cd frontend && npm ci)"
# Without a key in it the app could never update itself, and the publish scripts refuse it.
grep -q '^[^#]' "$ROOT/backend/shogai/update_keys.txt" || [ "$TRY" = 1 ] \
  || die "The app has no update key yet: ./scripts/update-key.sh create, then commit backend/shogai/update_keys.txt."

mkdir -p "$ROOT/build"
: > "$LOG"
started=$SECONDS
echo "Release gate for Shōgai $VERSION on $SYSTEM ($COMMIT); full output in $LOG"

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
step "App, package and its check" "$ROOT" env SHOGAI_CHECK_ALL="${SHOGAI_CHECK_ALL:-1}" "$ROOT/scripts/${BUILD%% *}" "${BUILD#* }"

grep -E '^(Built|The DMG|Gatekeeper|Not checked)' "$LOG" | sed 's/^/  /' || true
if [ "$TRY" = 1 ]; then
  echo "Gate passed in $((SECONDS - started)) s, as a try: nothing saved, nothing copied to $OUT."
  exit 0
fi
[ -n "$SAVED" ] || save_commit
mkdir -p "$OUT"
cp "$PACKAGE" "$PACKAGE.sha256" "$OUT/"
echo "Gate passed in $((SECONDS - started)) s: $OUT/$(basename "$PACKAGE") ($COMMIT), SHA256 $(cut -d' ' -f1 "$PACKAGE.sha256")"
echo "Publish it on GitHub's Releases page: ./scripts/$PUBLISH (--dry-run first shows what it would do)"
