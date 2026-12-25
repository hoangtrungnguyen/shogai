#!/usr/bin/env bash
# Install the Ubuntu package on a clean Ubuntu and let it update itself, without touching this computer: Canonical's
# minimal Ubuntu, unpacked in memory, in which this script is root but which can't reach anything outside it.
#
#   ./scripts/ubuntu-rehearsal.sh [PACKAGE.deb]     (default build/ubuntu/shogai_<VERSION>_amd64.deb)
#
# It checks that apt installs the package with what it says it needs and nothing else; that the app runs from /opt as an
# ordinary user; that Ubuntu knows its password prompt; and an update from end to end, through the real pkexec, polkit
# and apt, to the same app as version 99.0.0, from a stand-in for GitHub and signed with a key made here: refused without
# permission, then installed and opened by itself with the same data; a package swapped after the download is refused by
# the part that runs as root; and the command for an install by hand works. Only the password itself is left out: polkit
# is told yes or no.
#
# ./scripts/ubuntu-app.sh check runs it. The first time it downloads about 300 MB (kept in build/ubuntu-rehearsal), then
# it takes about a minute. Needs unshare and newuidmap (sudo apt install uidmap), 4 GB of free memory, and a system that
# lets programs make user namespaces, which Ubuntu does only for some. Exits with 3 where it can't run.
#
# Environment (optional): SHOGAI_REHEARSAL_PICTURES=1 saves pictures of the window in build/ubuntu-rehearsal/pictures.
set -euo pipefail

die() { echo "Rehearsal: $*" >&2; exit 1; }
cannot() { echo "$*" >&2; exit 3; }

# --------------------------------------------------------------------------------------------- inside, as root
OLD="" NEW=99.0.0 PORT=8900 SITE=8901
base="http://127.0.0.1:$PORT" own=/home/tester/.local/share/shogai

# prepare: the package's dependencies and what the rehearsal needs, on the bare system. Saved, so done once.
prepare() {
  echo 'APT::Sandbox::User "root";' > /etc/apt/apt.conf.d/99rehearsal
  { apt-get update -qq
    apt-get install -y --no-install-recommends /mnt/in/package.deb
    dpkg --verify shogai
    apt-get install -y --no-install-recommends xvfb dbus polkitd pkexec gnome-keyring iproute2 procps xdotool x11-utils \
      python3-gi gir1.2-gtk-3.0 fonts-noto-core
    useradd -m -s /bin/bash tester
    apt-get remove -y shogai
    apt-get clean
  } > /mnt/out/prepare.log 2>&1 || { tail -30 /mnt/out/prepare.log; die "The package does not install on a clean Ubuntu."; }
  tar --one-file-system --exclude=./mnt --exclude=./proc --exclude=./dev --exclude=./run --exclude='./tmp/*' \
    -C / -cpf /mnt/out/prepared.new .
}

log() { cat /home/tester/.local/state/shogai/shogai.log 2> /dev/null || true; }
wait_until() {
  local limit="$1" what="$2" start=$SECONDS
  shift 2
  until "$@"; do
    [ $((SECONDS - start)) -lt "$limit" ] || { log | tail -30 >&2; die "Timed out after $limit s: $what"; }
    sleep 0.2
  done
}
serves() { curl -fsS "$base/api/health" 2> /dev/null | grep -q "\"version\":\"$1\""; }
update_is() { curl -fsS "$base/api/update" 2> /dev/null | grep -q "\"phase\":\"$1\""; }
post() { curl -fsS -X POST "$base/api/$1" -H 'Content-Type: application/json' -d "${2:-}" -o /dev/null; }
logged() { log | grep -q "$1"; }
app_pid() { pgrep -u tester -x shogai || true; }
stopped() { [ -z "$(app_pid)" ]; }
installed() { dpkg-query --show --showformat='${Version}' shogai; }
picture() { [ ! -d /mnt/out/pictures ] || DISPLAY=:9 GDK_BACKEND=x11 python3 -c '
import sys, gi
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk
root = Gdk.get_default_root_window()
Gdk.pixbuf_get_from_window(root, 0, 0, root.get_width(), root.get_height()).savev(sys.argv[1], "png", [], [])' \
  "/mnt/out/pictures/$1.png" 2> /dev/null || true; }

# open_app: as the user tester. A model of its own (SHOGAI_LOCAL_LLM_MODEL) means there is none to download.
open_app() {
  setsid setpriv --reuid tester --regid tester --init-groups env -i HOME=/home/tester PATH=/usr/bin:/bin LANG=C.UTF-8 \
    DISPLAY=:9 GDK_BACKEND=x11 XDG_RUNTIME_DIR=/run/user/tester SHOGAI_PORT=$PORT SHOGAI_RELAY_POLL=0 SHOGAI_FEEDBACK_URL=off \
    SHOGAI_LOCAL_LLM_MODEL=/etc/hostname SHOGAI_UPDATE_URL="http://127.0.0.1:$SITE/update-ubuntu.json" \
    shogai > /tmp/app.log 2>&1 &
  wait_until 60 "the app opens" serves "$(cat /opt/shogai/app/VERSION)"
}
quit_app() {
  pkill -TERM -u tester -x shogai
  wait_until 30 "the app quits" stopped
}

# permission yes|no: what polkit answers when the app asks to install its update.
permission() {
  cat > /etc/polkit-1/rules.d/00-rehearsal.rules <<RULE
polkit.addRule(function(action, subject) {
  if (action.id == "app.shogai.Shogai.update" && subject.user == "tester")
    return polkit.Result.$([ "$1" = yes ] && echo YES || echo NO);
});
RULE
  sleep 1.5  # polkitd notices the changed file
}

# download: the app finds the new version, downloads it and has it ready.
download() {
  post update/check || die "The check for updates failed: $(curl -sS -X POST "$base/api/update/check")"
  update_is available || die "Version $NEW is not offered: $(curl -fsS "$base/api/update")"
  curl -fsS "$base/api/update" | grep -q '"by_hand":null' || die "The app can't update itself: $(curl -fsS "$base/api/update")"
  post update/download "{\"version\": \"$NEW\"}" || die "The download was refused."
  wait_until 60 "the update is downloaded and checked" update_is ready
}

run() {
  ip link set lo up
  # There is no network in here: what the package needs and prepare did not bring would be missed.
  apt-get install -y --no-install-recommends /mnt/in/package.deb > /tmp/install.log 2>&1 \
    || { tail -20 /tmp/install.log; die "The package does not install."; }
  OLD="$(cat /opt/shogai/app/VERSION)"
  dpkg --verify shogai || die "Installed files differ from the package's."
  [ -z "$(find /opt/shogai ! -user root -print -quit)" ] && [ -z "$(find /opt/shogai ! -type l -perm /022 -print -quit)" ] \
    || die "Someone else than root can change files in /opt/shogai."
  echo "Installed Shōgai $OLD on a clean $(. /etc/os-release; echo "$PRETTY_NAME"); its files belong to root."

  mkdir -p /run/dbus /run/user/tester
  chown tester: /run/user/tester && chmod 700 /run/user/tester
  dbus-daemon --system --fork
  /usr/lib/polkit-1/polkitd --no-debug > /tmp/polkitd.log 2>&1 &
  wait_until 10 "polkit knows the app's password prompt" eval 'pkaction | grep -q "^app.shogai.Shogai.update$"'
  [ "$(pkaction --verbose --action-id app.shogai.Shogai.update | grep -c 'implicit.*auth_admin$')" = 3 ] \
    || die "The update does not always ask for an administrator's password."
  pkaction --verbose --action-id app.shogai.Shogai.update | grep -q 'path.*/opt/shogai/install-update' || die "The prompt is not tied to install-update."
  echo "Ubuntu asks for an administrator's password before every update."

  # The new version: this app as 99.0.0. Both trust a key made here, in place of the developer's.
  local feed=(/opt/shogai/python/bin/python3 -I -B /mnt/scripts/update-feed.py) deb="shogai_${NEW}_amd64.deb"
  local keys=/opt/shogai/app/backend/shogai/update_keys.txt
  : > /tmp/keys.txt
  "${feed[@]}" key create --key /tmp/key --trust /tmp/keys.txt > /dev/null
  dpkg-deb --raw-extract /mnt/in/package.deb /tmp/new
  echo $NEW > /tmp/new/opt/shogai/app/VERSION
  cp /tmp/keys.txt "/tmp/new$keys"
  cp /tmp/keys.txt "$keys"
  sed -i "s/^Version: .*/Version: $NEW/" /tmp/new/DEBIAN/control
  (cd /tmp/new && find opt usr -type f -print0 | sort -z | xargs -0 md5sum) > /tmp/md5sums
  mv /tmp/md5sums /tmp/new/DEBIAN/md5sums
  mkdir /tmp/github
  dpkg-deb --root-owner-group -Zzstd -z1 --build /tmp/new "/tmp/github/$deb" > /dev/null
  echo "- A made-up change" > /tmp/news.md
  "${feed[@]}" make-ubuntu --key /tmp/key --deb "/tmp/github/$deb" --notes /tmp/news.md --url "http://127.0.0.1:$SITE/$deb" \
    --page https://example.com/ --out /tmp/github/update-ubuntu.json
  python3 -m http.server $SITE --bind 127.0.0.1 --directory /tmp/github > /dev/null 2>&1 &
  Xvfb :9 -screen 0 1320x900x24 -nolisten tcp > /dev/null 2>&1 &
  wait_until 20 "the screen" test -S /tmp/.X11-unix/X9

  # --- Without permission: everything stays, and the update still waits.
  permission no
  open_app
  post people '{"name": "Mai"}'
  picture 1-before
  download
  post update/restart "{\"version\": \"$NEW\"}"
  wait_until 30 "the app asks for permission" logged "Not updated: Ubuntu did not allow it"
  wait_until 30 "the app is back after a refusal" serves "$OLD"
  [ "$(installed)" = "${OLD/-/\~}" ] && update_is ready || die "A refused update changed something."
  sleep 1
  picture 2-refused
  echo "Without permission nothing is installed, and the app goes on as version $OLD."

  # --- With it.
  permission yes
  post update/restart "{\"version\": \"$NEW\"}"
  wait_until 60 "the new version opens by itself" serves $NEW
  [ "$(installed)" = $NEW ] && dpkg --verify shogai || die "Installed: $(installed)."
  [ "$(readlink "/proc/$(app_pid)/exe")" = /opt/shogai/shogai ] || die "An older program still runs."
  curl -fsS "$base/api/people" | grep -q '"Mai"' || die "The new version has other data."
  curl -fsS "$base/api/update" | grep -q "\"updated_from\":\"$OLD\"" || die "The new version does not say it is an update."
  [ -z "$(ls -A $own/updates/download)" ] && [ ! -e $own/updates/ready ] && [ -z "$(ls /var/tmp)" ] || die "The update left files behind."
  sleep 2
  picture 3-after
  echo "With permission apt installed $NEW, and it opened by itself with the same data."
  quit_app

  # --- A package swapped between the app's check and the install, by a program of the user's.
  dpkg --force-downgrade -i /mnt/in/package.deb > /dev/null 2>&1
  cp /tmp/keys.txt "$keys"
  open_app
  download
  setpriv --reuid tester --regid tester --init-groups sh -c 'cp /etc/hostname "$1.x"; mv "$1.x" "$1"' sh $own/updates/ready/shogai.deb
  post update/restart "{\"version\": \"$NEW\"}"
  wait_until 30 "the swapped package is refused" logged "not the published one, so it was not installed"
  wait_until 30 "the app is back after the refusal" serves "$OLD"
  [ "$(installed)" = "${OLD/-/\~}" ] || die "A swapped package was installed."
  sleep 1
  picture 4-swapped
  download
  echo "A package swapped after the download is refused as root, deleted, and downloaded again."

  # --- By hand, where the app can't ask for a password.
  mv /usr/bin/pkexec /usr/bin/pkexec.off
  local command
  command="$(curl -fsS "$base/api/update" | sed -n 's/.*"command":"\([^"]*\)".*/\1/p')"
  [ "$command" = "sudo /opt/shogai/install-update $own/updates/download/$deb $own/updates/update.json" ] \
    || die "The command to install it by hand is: $command"
  quit_app
  sh -c "${command#sudo }" > /tmp/by-hand.log 2>&1 && [ "$(installed)" = $NEW ] || { cat /tmp/by-hand.log; die "The command to install it by hand does not work."; }
  open_app
  curl -fsS "$base/api/people" | grep -q '"Mai"' || die "The version installed by hand has other data."
  quit_app
  echo "By hand: the command the app shows installs it, with the same checks."

  apt-get remove -y shogai > /dev/null 2>&1
  [ ! -e /opt/shogai ] && [ -d $own/data/people ] || die "Removing the app left its files, or took the user's data."
  echo "Removed: nothing left in /opt, the user's data still there."
}

# ------------------------------------------------------------------------------------------ outside, as yourself
case "${1:-}" in
  -h | --help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
  --prepare) prepare; exit 0 ;;
  --run) run; exit 0 ;;
  --enter)  # as root of a new namespace: unpack the system in $3 at /mnt, and go on in it
    shift
    mount -t tmpfs -o size=4g,mode=755 tmpfs /mnt
    tar --numeric-owner -xpf "$2" -C /mnt
    mkdir -p /mnt/dev /mnt/proc /mnt/run /mnt/mnt/in /mnt/mnt/out /mnt/mnt/scripts /mnt/tmp
    chmod 1777 /mnt/tmp
    mount --rbind /dev /mnt/dev
    mount -t proc proc /mnt/proc
    mount -t tmpfs -o mode=755 tmpfs /mnt/run
    touch /mnt/mnt/in/package.deb
    mount --bind "$3" /mnt/mnt/in/package.deb
    mount --bind "$4" /mnt/mnt/out
    mount --bind "$5" /mnt/mnt/scripts
    cp --remove-destination /etc/resolv.conf /mnt/etc/resolv.conf
    exec chroot /mnt /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive \
      bash /mnt/scripts/ubuntu-rehearsal.sh "$1" ;;
esac

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
DEB="${1:-$ROOT/build/ubuntu/shogai_${VERSION}_amd64.deb}"
[ -f "$DEB" ] || die "No package $DEB (./scripts/ubuntu-app.sh)."
DEB="$(cd "$(dirname "$DEB")" && pwd)/$(basename "$DEB")"
CACHE="$ROOT/build/ubuntu-rehearsal"
# Canonical's minimal Ubuntu, for the Ubuntu version the package is built on.
BASE=(26.04 ubuntu-base-26.04.1-base-amd64.tar.gz a496a960472ce474a59590b8987d3a1135d3cbef1991f3b1abe8cacfea8bf85a)
[ "$(. /etc/os-release; echo "$VERSION_ID")" = "${BASE[0]}" ] || cannot "the rehearsal knows only Ubuntu ${BASE[0]} (its base image is pinned in scripts/ubuntu-rehearsal.sh)"
for tool in unshare newuidmap curl; do command -v "$tool" > /dev/null || cannot "$tool is not installed"; done
new=(unshare --user --map-root-user --map-auto --mount --pid --fork --kill-child)
"${new[@]}" true 2> /dev/null || cannot "this system does not let the script make a user namespace"
[ "$(awk '/^MemAvailable/ { print int($2 / 1000000) }' /proc/meminfo)" -ge 4 ] || cannot "it needs 4 GB of free memory"

mkdir -p "$CACHE"
[ -z "${SHOGAI_REHEARSAL_PICTURES:-}" ] || mkdir -p "$CACHE/pictures"
# Prepared once for each list of dependencies.
stamp="${BASE[2]} $(dpkg-deb --field "$DEB" Depends) $(sed -n '/^prepare() {/,/^}/p' "$0" | sha256sum)"
if [ ! -f "$CACHE/prepared.tar" ] || [ "$(cat "$CACHE/stamp" 2> /dev/null)" != "$stamp" ]; then
  echo "Preparing a clean Ubuntu ${BASE[0]} (about 300 MB to download, once) ..."
  if [ ! -f "$CACHE/${BASE[1]}" ]; then  # it gets this name only once it is checked
    curl -fL --silent --show-error --retry 3 -o "$CACHE/${BASE[1]}.part" \
      "https://cdimage.ubuntu.com/ubuntu-base/releases/${BASE[0]}/release/${BASE[1]}"
    [ "$(sha256sum "$CACHE/${BASE[1]}.part" | cut -d' ' -f1)" = "${BASE[2]}" ] || die "Ubuntu's base image has the wrong SHA256."
    mv "$CACHE/${BASE[1]}.part" "$CACHE/${BASE[1]}"
  fi
  "${new[@]}" bash "$0" --enter --prepare "$CACHE/${BASE[1]}" "$DEB" "$CACHE" "$ROOT/scripts"
  mv "$CACHE/prepared.new" "$CACHE/prepared.tar"
  echo "$stamp" > "$CACHE/stamp"
fi
"${new[@]}" --net bash "$0" --enter --run "$CACHE/prepared.tar" "$DEB" "$CACHE" "$ROOT/scripts"
echo "Rehearsal passed."
