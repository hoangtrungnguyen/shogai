#!/usr/bin/env bash
# Publish the macOS app on the repository's GitHub Releases page: release v<version> with the DMG that
# scripts/release.sh checked and its SHA256 as downloads, install notes for beta users, and GitHub's list of the
# changes since the last release.
#
#   ./scripts/publish-release.sh             publish build/release/Shogai-<VERSION>-arm64.dmg
#   ./scripts/publish-release.sh --dry-run   check everything, show what would be published, change nothing
#   ./scripts/publish-release.sh --draft     publish as a draft: nothing is public until you press Publish on GitHub
#   Other options: --prerelease (a version with a hyphen, such as 1.0.0-beta.1, is one anyway),
#                  --notes FILE (Markdown put above the install notes), --dmg FILE (another DMG than the default)
#
# It publishes only a DMG it can trust, and refuses when:
#   - the DMG does not match its .sha256 file, or its name, the app's version and VERSION disagree;
#   - the app in it was built with uncommitted changes, or from a commit that is not on GitHub's main branch (merge
#     and push first: the release's tag points at that commit);
#   - release v<version> exists already (raise VERSION, or delete that release on GitHub first).
# GitHub makes the tag v<version> at the app's commit; git fetch --tags brings it here.
# While the app is signed ad hoc (no Apple Developer account yet), the notes say how to open it the first time.
#
# Needs gh, signed in with permission to write to the repository (gh auth login).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
die() { echo "$*" >&2; exit 1; }

DRY=0 DRAFT=0 PRE=0 NOTES="" DMG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --draft) DRAFT=1 ;;
    --prerelease) PRE=1 ;;
    --notes) NOTES="${2:?--notes needs a Markdown file}"; shift ;;
    --dmg) DMG="${2:?--dmg needs a DMG file}"; shift ;;
    -h | --help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option '$1' (see --help)" ;;
  esac
  shift
done
[ -z "$NOTES" ] || [ -f "$NOTES" ] || die "No notes file $NOTES."

command -v gh > /dev/null || die "gh is needed: brew install gh, then gh auth login."
gh auth status > /dev/null 2>&1 || die "gh is not signed in: gh auth login."
REPO="$(cd "$ROOT" && gh repo view --json nameWithOwner -q .nameWithOwner)"
BRANCH="$(cd "$ROOT" && gh repo view --json defaultBranchRef -q .defaultBranchRef.name)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"

# --- The DMG and its SHA256.
DMG="${DMG:-$ROOT/build/release/Shogai-$VERSION-arm64.dmg}"
[ -f "$DMG" ] || die "No $DMG: ./scripts/release.sh makes it, from a commit, once every check passes."
DMG="$(cd "$(dirname "$DMG")" && pwd)/$(basename "$DMG")"
[ -f "$DMG.sha256" ] || die "No $(basename "$DMG").sha256 beside the DMG."
(cd "$(dirname "$DMG")" && shasum -a 256 -c -s "$(basename "$DMG").sha256") || die "$DMG does not match its .sha256."
SHA256="$(cut -d' ' -f1 "$DMG.sha256")"

# --- What is inside: the app's version and commit (build-info.env), and whether it is signed with a Developer ID.
mnt="$(mktemp -d "${TMPDIR:-/tmp}/shogai-publish.XXXXXX")"
notes_file="$mnt.md"
trap 'hdiutil detach -quiet "$mnt" 2> /dev/null || true; rmdir "$mnt" 2> /dev/null || true; rm -f "$notes_file"' EXIT
hdiutil attach -quiet -readonly -nobrowse -noautoopen -mountpoint "$mnt" "$DMG" || die "Cannot open $DMG."
info="$mnt/Shogai.app/Contents/Resources/app"
[ -f "$info/build-info.env" ] && [ -f "$info/VERSION" ] || die "$DMG holds no Shogai.app with its build information."
app_version="$(tr -d '[:space:]' < "$info/VERSION")"
commit="$(sed -n 's/^SHOGAI_COMMIT=//p' "$info/build-info.env")"
built="$(sed -n 's/^SHOGAI_BUILD_DATE=//p' "$info/build-info.env")"
developer_id=0
codesign -dv --verbose=2 "$mnt/Shogai.app" 2>&1 | grep -q '^Authority=Developer ID Application' && developer_id=1
hdiutil detach -quiet "$mnt"

[ "$app_version" = "$VERSION" ] || die "The app in the DMG is version $app_version; VERSION says $VERSION."
[ "$(basename "$DMG")" = "Shogai-$app_version-arm64.dmg" ] || die "$(basename "$DMG") is not the name of version $app_version's DMG."
case "$commit" in
  "" | unknown) die "The app in the DMG does not say which commit it was built from." ;;
  *-dirty) die "The app in the DMG was built with uncommitted changes ($commit): commit, then ./scripts/release.sh." ;;
esac

# --- The commit: on GitHub's main branch, so the tag points at what everyone can see.
git -C "$ROOT" fetch -q origin "$BRANCH"
sha="$(git -C "$ROOT" rev-parse -q --verify "$commit^{commit}")" \
  || die "Commit $commit, which the app was built from, is not in this checkout."
git -C "$ROOT" merge-base --is-ancestor "$sha" "origin/$BRANCH" \
  || die "Commit $commit is not on GitHub's $BRANCH: merge it and push first (the release's tag points at it)."

# --- The release: new, its tag free or already at this commit.
TAG="v$app_version"
if url="$(gh release view "$TAG" --repo "$REPO" --json url -q .url 2> /dev/null)"; then
  die "Release $TAG exists: $url. Raise VERSION for a new release, or delete that one on GitHub first."
fi
tagged="$(git -C "$ROOT" ls-remote --tags origin "refs/tags/$TAG" "refs/tags/$TAG^{}" | tail -1 | cut -f1)"
[ -z "$tagged" ] || [ "$tagged" = "$sha" ] || die "Tag $TAG is on GitHub already, at ${tagged:0:7}, not at $commit."
[[ "$app_version" != *-* ]] || PRE=1

# --- The notes: yours (--notes), then how to install; GitHub appends the changes since the last release.
{
  if [ -n "$NOTES" ]; then cat "$NOTES"; echo; fi
  echo "## Install"
  echo
  echo "For a Mac with Apple silicon (M1 or later) and macOS 14 or later."
  echo
  echo "1. Download **Shogai-$app_version-arm64.dmg** below, open it and drag **Shogai** onto **Applications**."
  if [ "$developer_id" = 1 ]; then
    echo "2. Open Shōgai from Applications."
  else
    echo "2. Open Shōgai from Applications. This beta is not signed by Apple yet, so the first time macOS says it"
    echo "   could not verify it: click **Done**, open **System Settings ▸ Privacy & Security**, scroll to the"
    echo "   message about Shogai and click **Open Anyway**, then **Open**. You do this once."
  fi
  echo "3. On its first launch Shōgai downloads its local AI model (Qwen3.5-0.8B with vision, 738 MB) from Hugging"
  echo "   Face. It can go on in the background, or be skipped and started later on the Models page, where you can"
  echo "   also add a Gemini API key."
  echo
  echo "What you add is kept on this Mac, in ~/Library/Application Support/Shogai. Jobs you run on Gemini send their"
  echo "input to Google with your own key, the local model may look things up on the web while you are online, and"
  echo "replies you send through a relay go to that relay. If you allow it, ratings and weekly usage counts (never"
  echo "your notes or the people in them) go to the developer's feedback service on Google Cloud."
  echo
  echo "To check the download, put both files in one folder and run there:"
  echo "\`shasum -a 256 -c Shogai-$app_version-arm64.dmg.sha256\` (SHA256 \`$SHA256\`)."
  echo
  echo "Built from $sha on $built."
} > "$notes_file"

args=(release create "$TAG" "$DMG" "$DMG.sha256" --repo "$REPO" --target "$sha" --title "Shōgai $app_version"
  --notes-file "$notes_file" --generate-notes)
[ "$DRAFT" = 0 ] || args+=(--draft)
[ "$PRE" = 0 ] || args+=(--prerelease)

kind="release"
[ "$PRE" = 0 ] || kind="pre-release"
[ "$DRAFT" = 0 ] || kind="draft $kind"
echo "Shōgai $app_version: $kind $TAG on $REPO at ${sha:0:7} (on $BRANCH), built $built,"
echo "  signed $([ "$developer_id" = 1 ] && echo "with a Developer ID" || echo "ad hoc (the notes explain Open Anyway)")."
echo "  Downloads: $(basename "$DMG") ($(du -h "$DMG" | cut -f1 | tr -d ' ')), $(basename "$DMG").sha256"
if [ "$DRY" = 1 ]; then
  echo "Dry run: nothing published. It would run: gh ${args[*]}"
  echo "--- Notes (GitHub appends the changes since the last release):"
  cat "$notes_file"
  exit 0
fi

gh "${args[@]}" > /dev/null
url="$(gh release view "$TAG" --repo "$REPO" --json url -q .url)"
git -C "$ROOT" fetch -q --tags origin 2> /dev/null || true
if [ "$DRAFT" = 1 ]; then
  echo "Draft saved: $url. Press Publish release there to make it public (GitHub makes the tag then)."
else
  echo "Published: $url"
fi
