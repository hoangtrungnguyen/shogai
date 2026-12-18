#!/usr/bin/env bash
# Privacy and offline check of the macOS app (TSK-009.8), on a built Shogai.app:
#
#   ./scripts/privacy-check.sh [path/to/Shogai.app]      (default build/macos/Shogai.app)
#
# Starts the app as a user would have it offline (SHOGAI_OFFLINE=1, every AI job on the local model; a fresh HOME,
# the window hidden) and runs a full session through its API, with made-up personal details planted in it: adds a
# person, consumes a note (a phone number, an e-mail address), a link, a photo with GPS, a broken HEIC photo (its
# failure gets logged) and a voice memo, and asks the advisor about them. Meanwhile nettop records every outbound connection (no root needed) and ps the app's process
# tree. It passes when:
#   1. none of the app's processes (the app, its Python server, llama-server and their children, the window's WebKit
#      networking process) opened a connection to anything but this Mac;
#   2. the server and llama-server listen on 127.0.0.1 only (the public page is off);
#   3. the voice memo and the link were refused before anything was sent (the local model takes neither), and the
#      note, photo and chat ran on the local model;
#   4. feedback (ratings, usage counts: TSK-009.10) is off, as offline mode turns it off; scripts/macos-app.sh check
#      shows a fresh install sends nothing to the feedback service when it is on;
#   5. no planted detail is in any file the app wrote outside its data folder (its log, temporary files, WebKit's
#      cache and storage for the app), in the logs inside the data folder, in macOS's log for the app's processes, or
#      in a crash report.
# Needs the local model downloaded (./scripts/local-llm.sh download, both files: the photo needs vision); without it
# the check prints "Not checked" and passes, or fails with SHOGAI_CHECK_ALL=1 (scripts/release.sh sets it).
# Takes 3-5 minutes on an M4: the local model reads the note and the photo, merges them and answers the chat.
# SHOGAI_KEEP_CHECK=1 keeps the check's folder (the app's HOME, data, logs, captures) when it fails.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$(cd "${1:-$ROOT/build/macos/Shogai.app}" && pwd -P)"  # as ps and macOS's log name it: /var is /private/var
BUNDLE_ID=app.shogai.Shogai
MODELS="${SHOGAI_MODELS_DIR:-$HOME/.cache/shogai/models}"
PY=("$APP/Contents/Resources/python/bin/python3" -I -B)  # the app's own Python: no other needed

die() { echo "Privacy check failed: $*" >&2; exit 1; }
not_checked() {
  [ "${SHOGAI_CHECK_ALL:-}" != 1 ] || die "not checked (SHOGAI_CHECK_ALL=1): $*"
  echo "Not checked: $*"
}

[ -x "$APP/Contents/MacOS/Shogai" ] || die "no app at $APP (./scripts/macos-app.sh build)"
for file in Qwen3.5-0.8B-Q4_K_M.gguf Qwen3.5-0.8B-mmproj-F16.gguf; do
  [ -f "$MODELS/$file" ] || { not_checked "the offline session (no $file in $MODELS; ./scripts/local-llm.sh download)"; exit 0; }
done

tmp="$(mktemp -d "${TMPDIR:-/tmp}/shogai-privacy.XXXXXX")"
app_pid="" sampler="" capture="" passed=""
cleanup() {
  [ -z "$app_pid" ] || kill -9 "$app_pid" 2> /dev/null || true
  [ -z "$sampler" ] || kill "$sampler" 2> /dev/null || true
  [ -z "$capture" ] || kill "$capture" 2> /dev/null || true
  if [ -n "$passed" ] || [ "${SHOGAI_KEEP_CHECK:-}" != 1 ]; then rm -rf "$tmp"; else echo "Kept $tmp." >&2; fi
}
trap cleanup EXIT
mkdir -p "$tmp/home" "$tmp/apptmp" "$tmp/in"
home="$tmp/home" own="$tmp/home/Library/Application Support/Shogai"

free_port() { "${PY[@]}" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
answers() { curl -fsS "$1" -o /dev/null 2> /dev/null; }
wait_until() {
  local limit="$1" what="$2" start=$SECONDS
  shift 2
  until "$@"; do
    [ $((SECONDS - start)) -lt "$limit" ] || { tail -30 "$home/Library/Logs/Shogai/shogai.log" >&2 || true; die "timed out after $limit s: $what"; }
    sleep 0.5
  done
}
listening_on() { lsof -nP -a -p "$1" -iTCP -sTCP:LISTEN -Fn 2> /dev/null | sed -n 's/^n//p' | sort -u | tr '\n' ' '; }

# The planted details. Each is unusual enough that finding it anywhere means it came from this session.
NAME="Quillon Brevaszky" PHONE="+84 977 316 452" EMAIL="q.brevaszky@example.org"
NOTE="$NAME's phone is $PHONE and e-mail $EMAIL. He runs the zorbifelt club on Thursdays."
QUESTION="What gift suits $NAME for the marzipanolith party? What is his phone number?"
CANARIES=(brevaszky quillon "977 316 452" 977316452 zorbifelt marzipanolith)

"${PY[@]}" - "$tmp/in/Brevaszky birthday.jpg" "$tmp/in/brevaszky voice memo.wav" <<'EOF'
import math, struct, sys, wave
from PIL import Image, ImageDraw
photo = Image.new("RGB", (640, 480), (120, 170, 220))
draw = ImageDraw.Draw(photo)
draw.ellipse((220, 120, 420, 320), fill=(250, 210, 160))
draw.rectangle((0, 380, 640, 480), fill=(60, 140, 60))
exif = Image.Exif()
exif[0x8825] = {1: "N", 2: (10.0, 46.0, 36.84), 3: "E", 4: (106.0, 42.0, 3.24)}  # GPS: Ho Chi Minh City
exif[0x9003] = "2026:11:02 18:30:00"
photo.save(sys.argv[1], exif=exif)
with wave.open(sys.argv[2], "wb") as memo:  # one second of a tone: the voice memo's content is never read here
    memo.setnchannels(1); memo.setsampwidth(2); memo.setframerate(16000)
    memo.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 8))) for i in range(16000)))
EOF
printf 'not a photo' > "$tmp/in/Brevaszky cake.heic"  # a broken photo: its failure is logged, without its name

# Who did what: ps every 0.2 s (the app's process tree, short-lived children included), nettop every second
# (connections to anything but this Mac, by process; it also reports connections that closed between samples).
( while :; do ps -axo pid=,ppid=,comm= >> "$tmp/ps.txt"; echo -- >> "$tmp/ps.txt"; sleep 0.2; done ) &
sampler=$!
nettop -L 0 -s 1 -n -x -t external > "$tmp/nettop.csv" 2> "$tmp/nettop.err" &
capture=$!
sleep 1.5
kill -0 "$capture" 2> /dev/null || { cat "$tmp/nettop.err" >&2; die "nettop did not start."; }

webkit_before=" $(pgrep -f com.apple.WebKit | tr '\n' ' ') "
port="$(free_port)" lport="$(free_port)" base=""
base="http://127.0.0.1:$port"
started="$(date '+%Y-%m-%d %H:%M:%S')"
touch "$tmp/start"
(cd "$home" && exec env -i HOME="$home" PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8 TMPDIR="$tmp/apptmp" \
  SHOGAI_PORT="$port" SHOGAI_APP_HIDDEN=1 SHOGAI_OFFLINE=1 SHOGAI_PROVIDER=local SHOGAI_MODELS_DIR="$MODELS" \
  SHOGAI_LOCAL_LLM_URL="http://127.0.0.1:$lport/v1" SHOGAI_LOCAL_LLM_MIRROR=http://127.0.0.1:9 \
  "$APP/Contents/MacOS/Shogai") > "$tmp/app-stdout.log" 2>&1 &
app_pid=$!
wait_until 60 "the app's server answers" answers "$base/api/health"
curl -fsS "$base/api/health" | grep -q '"offline":true' || die "the app is not in offline mode."
# Feedback (TSK-009.10) goes to a service on the internet, so offline mode turns it off: no quick form, no counts.
curl -fsS "$base/api/health" | grep -q '"feedback":false' || die "feedback is on in offline mode."
[ "$(curl -s -o /dev/null -w '%{http_code}' "$base/api/feedback")" = 404 ] || die "feedback answers in offline mode."
wait_until 180 "the local model answers" answers "http://127.0.0.1:$lport/health"
server="$(lsof -nP -t -iTCP:"$port" -sTCP:LISTEN | head -1)" llama="$(lsof -nP -t -iTCP:"$lport" -sTCP:LISTEN | head -1)"
[ "$(listening_on "$server")" = "127.0.0.1:$port " ] || die "the server listens on: $(listening_on "$server")"
[ "$(listening_on "$llama")" = "127.0.0.1:$lport " ] || die "llama-server listens on: $(listening_on "$llama")"
[ -z "$(listening_on "$app_pid")" ] || die "the app itself listens on: $(listening_on "$app_pid")"
echo "Listens on 127.0.0.1 only: server :$port, local model :$lport; public page off."

# The window's own WebKit networking process: new since the launch, holding the app's WebKit cache open.
webkit=""
for pid in $(pgrep -f com.apple.WebKit.Networking || true); do
  case "$webkit_before" in *" $pid "*) continue ;; esac
  lsof -p "$pid" -Fn 2> /dev/null | grep -q "/$BUNDLE_ID/" && webkit="$webkit $pid"
done
[ -n "$webkit" ] || die "found no WebKit networking process for the window."

# The session.
curl -fsS -X POST "$base/api/people" -H 'Content-Type: application/json' \
  -d "{\"name\": \"$NAME\", \"relationship\": \"friend from the zorbifelt club\"}" > /dev/null
slug="$(curl -fsS "$base/api/people" | "${PY[@]}" -c 'import json, sys; print(json.load(sys.stdin)[0]["slug"])')"
job="$(curl -fsS "$base/api/ingest" --form-string "person=$slug" --form-string "thoughts=$NOTE" \
  --form-string 'links=["https://example.com/brevaszky-zorbifelt"]' \
  --form-string 'manifest=[{"kind": "image", "note": "birthday dinner"}, {"kind": "image"}, {"kind": "audio", "note": "voice memo"}]' \
  -F "files=@$tmp/in/Brevaszky birthday.jpg;type=image/jpeg" -F "files=@$tmp/in/Brevaszky cake.heic;type=image/heic" \
  -F "files=@$tmp/in/brevaszky voice memo.wav;type=audio/wav" \
  | "${PY[@]}" -c 'import json, sys; print(json.load(sys.stdin)["id"])')"
job_over() { curl -fsS "$base/api/jobs/$job" | "${PY[@]}" -c 'import json, sys; sys.exit(json.load(sys.stdin)["status"] == "running")'; }
wait_until 600 "the consume job ends" job_over
curl -fsS "$base/api/jobs/$job" > "$tmp/job.json"
curl -fsS -N "$base/api/chat" -H 'Content-Type: application/json' --max-time 300 \
  -d "{\"messages\": [{\"role\": \"user\", \"content\": \"$QUESTION\"}], \"focus\": [\"$slug\"]}" > "$tmp/chat.sse"
"${PY[@]}" - "$tmp/job.json" "$tmp/chat.sse" <<'EOF'
import json, sys
job = json.load(open(sys.argv[1]))
items = {e["id"]: e for e in job["events"] if e.get("type") == "item" and e.get("status") in ("done", "error")}
kinds = {i["id"]: i["kind"] for e in job["events"] if e.get("type") == "plan" for i in e.get("items", [])}
offline = "Offline mode is on"
problems, lines = [], []
for item_id, event in sorted(items.items()):
    kind, status, message = kinds.get(item_id, "?"), event["status"], event.get("message", "")
    lines.append(f"{kind} {status}")
    if kind in ("audio", "academic", "video") and not (status == "error" and offline in message):
        problems.append(f"the {kind} item was not refused offline ({status}: {message[:120]})")
    if kind in ("text", "image") and offline in message:
        problems.append(f"the {kind} item went to the cloud instead of the local model")
events = [json.loads(line[5:]) for line in open(sys.argv[2]) if line.startswith("data:")]
chat = [e.get("type") for e in events]
if "done" not in chat or any(offline in str(e.get("message", "")) for e in events):
    problems.append(f"the advisor chat did not run on the local model: {[e for e in events if e.get('type') == 'error']}")
print(f"Session: {', '.join(lines)}; profile {job['status']}; chat answered ({chat.count('text')} parts).")
if problems:
    sys.exit("Privacy check failed: " + "; ".join(problems))
EOF

kill -TERM "$app_pid"
wait_until 60 "the app quits" sh -c "! kill -0 $app_pid 2> /dev/null"
app_pid=""
sleep 2  # nettop's last sample
{ kill "$capture" "$sampler" && wait "$capture" "$sampler"; } 2> /dev/null || true
capture="" sampler=""

# 1. Connections: the app's processes (its tree from the ps samples, and the window's WebKit networking process).
"${PY[@]}" - "$tmp/ps.txt" "$tmp/nettop.csv" "$APP" "$webkit" <<'EOF'
import collections, re, sys
ps, capture, app, webkit = sys.argv[1:]
seen = set()
for line in open(ps, errors="replace"):
    m = re.match(r"\s*(\d+)\s+(\d+)\s+(.*)", line)
    if m:
        seen.add((int(m[1]), int(m[2]), m[3].strip()))
ours = {pid for pid, _, comm in seen if comm == f"{app}/Contents/MacOS/Shogai"}
grown = True
while grown:
    new = {pid for pid, parent, _ in seen if parent in ours} - ours
    ours |= new
    grown = bool(new)
ours |= {int(p) for p in webkit.split()}
names = {comm.rsplit("/", 1)[-1] for pid, _, comm in seen if pid in ours and comm.startswith("/")}
# nettop lists a connection only while it is open; one that opened and closed between two samples (a quick request)
# still shows in its process's row, as bytes in and out on interfaces other than loopback.
flows, traffic, others, process = collections.defaultdict(set), collections.Counter(), set(), None
for line in open(capture, errors="replace"):
    f = line.rstrip("\n").split(",")
    if len(f) < 6 or f[0] == "time":
        continue
    if not f[1].startswith(("tcp", "udp")):
        m = re.match(r"(.+)\.(\d+)$", f[1])
        process = (m[1], int(m[2])) if m else None
        if process and process[1] in ours:
            traffic[process] = max(traffic[process], sum(int(x) for x in f[4:6] if x.isdigit()))
        elif process:
            others.add(process)
    elif process and process[1] in ours:
        flows[process].add(f[1])
out = {p for p in traffic if traffic[p]} | set(flows)
if out:
    sys.exit("Privacy check failed: the app's processes connected out:\n" +
             "\n".join(f"  {n}.{p}: {traffic[(n, p)]} bytes; {', '.join(sorted(flows[(n, p)])[:5]) or 'closed by the next sample'}"
                       for n, p in sorted(out)))
print(f"No outbound connection from the app's processes ({', '.join(sorted(names))}, the window's WebKit "
      f"networking) during the session; nettop saw {len(others)} other processes connect out meanwhile.")
EOF

grep -q "could not convert a photo" "$home/Library/Logs/Shogai/shogai.log" \
  || die "the broken photo's failure is not in the app's log: the check did not test that line."

# 4. The planted details: in no file the app wrote outside its data folder, nor in a log, nor in a crash report.
/usr/bin/log show --start "$started" --style compact \
  --predicate "processImagePath BEGINSWITH \"$APP\" OR processIdentifier IN {$(echo "$webkit" | tr -s ' ' ',' | sed 's/^,//')}" \
  > "$tmp/unified.log" 2> /dev/null || true
crashes="$(find "$HOME/Library/Logs/DiagnosticReports" -newer "$tmp/start" \( -name 'Shogai*' -o -name 'python3*' \
  -o -name 'llama-server*' -o -name 'heic2png*' \) 2> /dev/null || true)"
[ -z "$crashes" ] || die "the session crashed:"$'\n'"$crashes"
"${PY[@]}" - "${CANARIES[@]}" <<EOF
import os, sys
from pathlib import Path
canaries = sys.argv[1:]
needles = [(c, form.encode(enc)) for c in canaries for form in {c, c.title(), c.upper()} for enc in ("utf-8", "utf-16-le")]
data = Path("$own/data")
start = os.stat("$tmp/start").st_mtime
places = [Path("$home"), Path("$tmp/apptmp"), Path("$tmp/app-stdout.log"), Path("$tmp/unified.log"),
          # WebKit keeps the window's cache and storage under the user's real home, not the app's HOME.
          Path.home() / "Library/Caches/$BUNDLE_ID", Path.home() / "Library/WebKit/$BUNDLE_ID",
          Path.home() / "Library/HTTPStorages/$BUNDLE_ID"]
found, scanned = [], 0
for place in places:
    files = [place] if place.is_file() else [Path(d, f) for d, _, fs in os.walk(place) for f in fs]
    for path in files:
        inside = data in path.parents
        if inside and path.parent != data / "logs":  # the data folder holds personal data by design; its logs must not
            continue
        try:
            if place.is_relative_to(Path.home() / "Library") and path.stat().st_mtime < start:
                continue  # written before this session: the user's own use of the app
            blob = path.read_bytes()
        except OSError:
            continue
        scanned += 1
        hits = sorted({c for c, n in needles if n in blob or n in path.name.encode()})
        if hits:
            found.append(f"  {path}: {', '.join(hits)}")
if found:
    sys.exit("Privacy check failed: planted details outside the data folder:\n" + "\n".join(found))
print(f"No planted detail in the {scanned} files the app wrote outside its data folder, its logs, "
      "macOS's log of its processes or a crash report.")
EOF
passed=1
echo "Privacy check passed."
