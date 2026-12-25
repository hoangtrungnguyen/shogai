#!/usr/bin/env bash
# Add the Ubuntu package to a release that scripts/publish-release.sh has made: shogai_<version>_amd64.deb, its SHA256,
# and update-ubuntu.json, signed with the update key (scripts/update-key.sh). Installed Ubuntu apps read the latest
# release's once a day and offer that version to their users.
#
#   ./scripts/publish-ubuntu.sh             add build/ubuntu/shogai_<VERSION>_amd64.deb to release v<VERSION>
#   ./scripts/publish-ubuntu.sh --dry-run   check everything, show what would be published, change nothing
#   Other options: --notes FILE (what's new, in Markdown; default: what the Mac app's update says),
#                  --key FILE (the signing key from a file, instead of this computer's keyring)
#
# Run it on the Ubuntu computer that built the package, after the Mac's release: the same version, from the same commit.
# Never publish a release with only an Ubuntu package: Mac apps look for update.json in the latest release.
#
# It refuses when:
#   - the package does not match its .sha256 file, or its version and VERSION disagree;
#   - it was built with uncommitted changes, or from another commit than the release's tag;
#   - this computer lacks the update key, or the app in the package does not trust it;
#   - there is no release v<VERSION>, or it has an Ubuntu package already (raise VERSION: installed apps would never see
#     a changed package of a version they have).
#
# Needs gh, signed in with permission to write to the repository (gh auth login), and uv.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
die() { echo "$*" >&2; exit 1; }

DRY=0 NOTES="" KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --notes) NOTES="${2:?--notes needs a Markdown file}"; shift ;;
    --key) KEY="${2:?--key needs a file}"; shift ;;
    -h | --help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "Unknown option '$1' (see --help)" ;;
  esac
  shift
done
[ -z "$NOTES" ] || [ -f "$NOTES" ] || die "No notes file $NOTES."
for tool in gh uv dpkg-deb; do command -v "$tool" > /dev/null || die "$tool is needed."; done
gh auth status > /dev/null 2>&1 || die "gh is not signed in: gh auth login."
REPO="$(cd "$ROOT" && gh repo view --json nameWithOwner -q .nameWithOwner)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
TAG="v$VERSION"

# --- The package: whole, this version, from a commit.
DEB="$ROOT/build/ubuntu/shogai_${VERSION}_amd64.deb"
[ -f "$DEB" ] && [ -f "$DEB.sha256" ] || die "No $DEB with its .sha256: ./scripts/ubuntu-app.sh check makes them."
(cd "$(dirname "$DEB")" && sha256sum --check --status "$(basename "$DEB").sha256") || die "$DEB does not match its .sha256."
[ "$(dpkg-deb --field "$DEB" Version)" = "${VERSION/-/\~}" ] || die "The package is not version $VERSION."
build="$(dpkg-deb --fsys-tarfile "$DEB" | tar -xO ./opt/shogai/app/build-info.env)"
commit="$(sed -n 's/^SHOGAI_COMMIT=//p' <<< "$build")"
fallback="$(sed -n 's/^SHOGAI_LOCAL_LLM_FALLBACK=//p' <<< "$build")"
case "$commit" in
  "" | unknown) die "The package does not say which commit it was built from." ;;
  *-dirty) die "The package was built with uncommitted changes ($commit): commit, then ./scripts/ubuntu-app.sh check." ;;
esac

# --- The release: there, at the same commit, without a package.
release="$(gh release view "$TAG" --repo "$REPO" --json url,isDraft,isPrerelease,assets 2> /dev/null)" \
  || die "There is no release $TAG yet: publish the Mac app first (./scripts/publish-release.sh, on the Mac)."
field() { python3 -c 'import json, sys; print(eval(sys.argv[1], {"r": json.load(sys.stdin)}))' "$1" <<< "$release"; }
[ "$(field 'any(a["name"].endswith(".deb") or a["name"] == "update-ubuntu.json" for a in r["assets"])')" = False ] \
  || die "Release $TAG has an Ubuntu package already. Raise VERSION for a new one."
[ "$(field 'any(a["name"] == "update.json" for a in r["assets"])')" = True ] || die "Release $TAG has no update.json, which Mac apps need."
git -C "$ROOT" fetch -q --tags origin
sha="$(git -C "$ROOT" rev-parse -q --verify "$commit^{commit}")" || die "Commit $commit, which the package was built from, is not in this checkout."
tagged="$(git -C "$ROOT" ls-remote --tags origin "refs/tags/$TAG" "refs/tags/$TAG^{}" | tail -1 | cut -f1)"
[ "$tagged" = "$sha" ] || die "The package was built from $commit, but release $TAG is ${tagged:0:7}: check out $TAG, then ./scripts/ubuntu-app.sh check."

# --- update-ubuntu.json, signed. Installed apps take the package at this address only if it has the SHA256 signed here.
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
feed="$work/update-ubuntu.json"
tool=(uv run --quiet --project "$ROOT/backend" python "$ROOT/scripts/update-feed.py")
if [ -z "$NOTES" ]; then
  gh release download "$TAG" --repo "$REPO" --pattern update.json --dir "$work"
  NOTES="$work/notes.md"
  "${tool[@]}" notes "$work/update.json" > "$NOTES"
fi
"${tool[@]}" make-ubuntu --deb "$DEB" --url "https://github.com/$REPO/releases/download/$TAG/$(basename "$DEB")" \
  --page "https://github.com/$REPO/releases/tag/$TAG" --notes "$NOTES" --out "$feed" ${KEY:+--key "$KEY"} \
  || die "No update-ubuntu.json, so nothing is published."

echo "Shōgai $VERSION for Ubuntu: add to $(field 'r["url"]')$([ "$(field 'r["isDraft"]')" = False ] || echo " (a draft)")"
echo "  $(basename "$DEB") ($(du -h "$DEB" | cut -f1), glibc $(dpkg-deb --field "$DEB" Depends | sed -n 's/.*libc6 (>= \([0-9.]*\)).*/\1/p') or later), its .sha256, update-ubuntu.json; built from ${sha:0:7}."
[ -z "$fallback" ] || echo "  It holds the address $fallback, for when Hugging Face can't be reached: everyone who has the package can read it."
if [ "$(field 'r["isPrerelease"]')" = True ]; then
  echo "  Installed apps don't offer a pre-release."
else
  echo "  Installed apps offer it within a day."
fi
if [ "$DRY" = 1 ]; then
  echo "Dry run: nothing published. update-ubuntu.json:"
  cat "$feed"
  exit 0
fi

gh release upload "$TAG" "$DEB" "$DEB.sha256" --repo "$REPO"
gh release upload "$TAG" "$feed" --repo "$REPO"  # last: it announces the package, which has to be there
echo "Published: $(field 'r["url"]')"
latest="https://github.com/$REPO/releases/latest/download/update-ubuntu.json"
if [ "$(field 'r["isDraft"] or r["isPrerelease"]')" = False ] && ! curl -fsSL --retry 3 "$latest" | cmp -s - "$feed"; then
  echo "Careful: $latest is not this release's (yet), so installed apps don't offer $VERSION." >&2
fi
