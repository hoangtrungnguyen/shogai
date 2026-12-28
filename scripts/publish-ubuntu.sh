#!/usr/bin/env bash
# Add the Ubuntu package to a release that scripts/publish-release.sh has made: shogai_<version>_amd64.deb, its SHA256,
# and update-ubuntu.json, signed with the update key (scripts/update-key.sh). Installed Ubuntu apps read the latest
# release's once a day and offer that version to their users.
#
#   ./scripts/publish-ubuntu.sh             add build/release/shogai_<VERSION>_amd64.deb to release v<VERSION>
#   ./scripts/publish-ubuntu.sh --alone --notes FILE   make release v<VERSION> with the Ubuntu package only
#   ./scripts/publish-ubuntu.sh --dry-run   check everything, show what would be published, change nothing
#   Other options: --notes FILE (what's new, in Markdown; default: what the Mac app's update says),
#                  --key FILE (the signing key from a file, instead of this computer's keyring)
#
# Run it on the Ubuntu computer that built the package with scripts/release.sh, after the Mac's release. Which of the two
# computers built the version first doesn't matter: release.sh has the second one build the commit of the first.
#
# --alone is for a version that has no Mac app. Mac apps and the website look for the Mac app in the release that GitHub
# calls the latest, so that stays the one before. Installed Ubuntu apps look there too, so they do not offer this version:
# it is there to be downloaded, needs no update-ubuntu.json, and so no update key.
#
# It refuses when:
#   - the package does not match its .sha256 file, or its version and VERSION disagree;
#   - it was built with uncommitted changes, or from another commit than the release's tag (--alone: from a commit that is
#     not on GitHub's main branch);
#   - this computer lacks the update key, or the app in the package does not trust it (not with --alone);
#   - there is no release v<VERSION> (--alone: there is one), or it has an Ubuntu package already (raise VERSION: installed
#     apps would never see a changed package of a version they have).
#
# Needs gh, signed in with permission to write to the repository (gh auth login), and uv.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
die() { echo "$*" >&2; exit 1; }

DRY=0 ALONE=0 NOTES="" KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --alone) ALONE=1 ;;
    --notes) NOTES="${2:?--notes needs a Markdown file}"; shift ;;
    --key) KEY="${2:?--key needs a file}"; shift ;;
    -h | --help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "Unknown option '$1' (see --help)" ;;
  esac
  shift
done
[ -z "$NOTES" ] || [ -f "$NOTES" ] || die "No notes file $NOTES."
[ "$ALONE" = 0 ] || [ -n "$NOTES" ] || die "--alone needs --notes FILE: there is no Mac release to take what's new from."
for tool in gh uv dpkg-deb; do command -v "$tool" > /dev/null || die "$tool is needed."; done
gh auth status > /dev/null 2>&1 || die "gh is not signed in: gh auth login."
REPO="$(cd "$ROOT" && gh repo view --json nameWithOwner -q .nameWithOwner)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
TAG="v$VERSION"

# --- The package: whole, this version, from a commit.
DEB="$ROOT/build/release/shogai_${VERSION}_amd64.deb"
[ -f "$DEB" ] && [ -f "$DEB.sha256" ] || die "No $DEB with its .sha256: ./scripts/release.sh makes them, once every check passes."
(cd "$(dirname "$DEB")" && sha256sum --check --status "$(basename "$DEB").sha256") || die "$DEB does not match its .sha256."
[ "$(dpkg-deb --field "$DEB" Version)" = "${VERSION/-/\~}" ] || die "The package is not version $VERSION."
build="$(dpkg-deb --fsys-tarfile "$DEB" | tar -xO ./opt/shogai/app/build-info.env)"
commit="$(sed -n 's/^SHOGAI_COMMIT=//p' <<< "$build")"
fallback="$(sed -n 's/^SHOGAI_LOCAL_LLM_FALLBACK=//p' <<< "$build")"
case "$commit" in
  "" | unknown) die "The package does not say which commit it was built from." ;;
  *-dirty) die "The package was built with uncommitted changes ($commit): commit, then ./scripts/release.sh." ;;
esac

glibc="$(dpkg-deb --field "$DEB" Depends | sed -n 's/.*libc6 (>= \([0-9.]*\)).*/\1/p')"
mirror=""
[ -z "$fallback" ] || mirror="  It holds the address $fallback, for when Hugging Face can't be reached: everyone who has the package can read it."
git -C "$ROOT" fetch -q origin  # without --tags, which fails if the version's tag was deleted and saved anew
sha="$(git -C "$ROOT" rev-parse -q --verify "$commit^{commit}")" || die "Commit $commit, which the package was built from, is not in this checkout."
tagged="$(git -C "$ROOT" ls-remote --tags origin "refs/tags/$TAG" "refs/tags/$TAG^{}" | tail -1 | cut -f1)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# --- A release of its own, which GitHub does not call the latest.
if [ "$ALONE" = 1 ]; then
  ! url="$(gh release view "$TAG" --repo "$REPO" --json url -q .url 2> /dev/null)" || die "Release $TAG exists: $url. Leave out --alone to add to it, or raise VERSION."
  BRANCH="$(cd "$ROOT" && gh repo view --json defaultBranchRef -q .defaultBranchRef.name)"
  git -C "$ROOT" merge-base --is-ancestor "$sha" "origin/$BRANCH" || die "Commit $commit is not on GitHub's $BRANCH: merge it and push first."
  [ -z "$tagged" ] || [ "$tagged" = "$sha" ] || die "Tag $TAG is on GitHub already, at ${tagged:0:7}, not at $commit."
  latest="$(gh release view --repo "$REPO" --json tagName -q .tagName)"
  {
    cat "$NOTES"
    cat <<NOTES

## Install on Ubuntu

For a PC with a 64-bit Intel or AMD processor with AVX2 (most since 2013) and Ubuntu 24.04 or later. There is no Mac app in
this release: the newest one is in [$latest](https://github.com/$REPO/releases/tag/$latest).

1. Download **$(basename "$DEB")** below.
2. Open a terminal and run:
   \`\`\`
   sudo apt install ~/Downloads/$(basename "$DEB")
   \`\`\`
3. Open **Shōgai** from your apps. On its first launch it downloads its local AI model (Qwen3.5-0.8B with vision, 738 MB)
   from Hugging Face. That can go on in the background, or be skipped and started later on the Models page, where you can
   also add a Gemini API key.

What you add is kept on this computer, in \`~/.local/share/shogai\` (File ▸ Change Data Folder… picks another folder);
removing the app (\`sudo apt remove shogai\`) leaves it there. Jobs you run on Gemini send their input to Google with your own key, the local model may look things up on the web
while you are online, and replies you send through a relay go to that relay. Once a day Shōgai asks GitHub for a newer
version (Settings ▸ Updates turns that off). If you allow it, ratings and weekly usage counts (never your notes or the
people in them) go to the developer's feedback service on Google Cloud.

To check the download, put both files in one folder and run there:
\`sha256sum -c $(basename "$DEB").sha256\` (SHA256 \`$(cut -d' ' -f1 "$DEB.sha256")\`).

Built from $sha.
NOTES
  } > "$work/release.md"
  args=(release create "$TAG" "$DEB" "$DEB.sha256" --repo "$REPO" --target "$sha" --title "Shōgai $VERSION for Ubuntu"
    --notes-file "$work/release.md" --latest=false)
  echo "Shōgai $VERSION for Ubuntu only: release $TAG on $REPO at ${sha:0:7}; $latest stays the latest."
  echo "  Downloads: $(basename "$DEB") ($(du -h "$DEB" | cut -f1), glibc $glibc or later), its .sha256."
  [ -z "$mirror" ] || echo "$mirror"
  if [ "$DRY" = 1 ]; then
    echo "Dry run: nothing published. It would run: gh ${args[*]}"
    echo "--- Notes:"
    cat "$work/release.md"
    exit 0
  fi
  gh "${args[@]}" > /dev/null
  echo "Published: $(gh release view "$TAG" --repo "$REPO" --json url -q .url)"
  now="$(gh release view --repo "$REPO" --json tagName -q .tagName)"
  [ "$now" = "$latest" ] || { echo "Careful: GitHub now calls $now the latest release. Mac apps need $latest there: gh release edit $latest --latest" >&2; exit 1; }
  exit 0
fi

# --- The release: there, at the same commit, without a package.
release="$(gh release view "$TAG" --repo "$REPO" --json url,isDraft,isPrerelease,assets 2> /dev/null)" \
  || die "There is no release $TAG yet: publish the Mac app first (./scripts/publish-release.sh, on the Mac)."
field() { python3 -c 'import json, sys; print(eval(sys.argv[1], {"r": json.load(sys.stdin)}))' "$1" <<< "$release"; }
[ "$(field 'any(a["name"].endswith(".deb") or a["name"] == "update-ubuntu.json" for a in r["assets"])')" = False ] \
  || die "Release $TAG has an Ubuntu package already. Raise VERSION for a new one."
[ "$(field 'any(a["name"] == "update.json" for a in r["assets"])')" = True ] || die "Release $TAG has no update.json, which Mac apps need."
[ "$tagged" = "$sha" ] || die "The package was built from $commit, but release $TAG is ${tagged:0:7}: ./scripts/release.sh builds that commit."

# --- update-ubuntu.json, signed. Installed apps take the package at this address only if it has the SHA256 signed here.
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
echo "  $(basename "$DEB") ($(du -h "$DEB" | cut -f1), glibc $glibc or later), its .sha256, update-ubuntu.json; built from ${sha:0:7}."
[ -z "$mirror" ] || echo "$mirror"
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
