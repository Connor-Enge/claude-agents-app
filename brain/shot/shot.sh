#!/bin/bash
# shot.sh <url> <out-prefix>
# Writes <out-prefix>-top.png (first 1440x900 screen) and <out-prefix>-full.jpg (whole page, 720 wide)
# and prints one line of JSON. Always exits within 60 seconds and leaves no process behind.
# ok=true means the pictures were taken; check http_status for 404s and the like.

DIR="$(cd "$(dirname "$0")" && pwd)"
ELECTRON="$HOME/.claude/vibe/app/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron"

fail() {   # $1 = plain-English reason (no double quotes or backslashes)
  printf '{"ok": false, "title": "", "final_url": "", "http_status": null, "page_height": 0, "screens": 0, "capped": false, "top": "", "full": "", "login_wall": false, "error": "%s"}\n' "$1"
}

if [ -z "$1" ] || [ -z "$2" ]; then fail "Usage: shot.sh <url> <out-prefix>"; exit 2; fi
if [ ! -x "$ELECTRON" ]; then fail "The Electron runtime is missing at $ELECTRON."; exit 1; fi

mkdir -p "$DIR/profile"
RUN="$(mktemp -d "$DIR/profile/run.XXXXXX")" || { fail "Could not make a scratch profile folder."; exit 1; }
RESULT="$RUN/result.json"

env -u ELECTRON_RUN_AS_NODE SHOT_URL="$1" SHOT_OUT="$2" SHOT_RESULT="$RESULT" SHOT_DATA="$RUN/data" \
  "$ELECTRON" "$DIR" --user-data-dir="$RUN/data" --no-first-run --no-default-browser-check \
  >"$RUN/log" 2>&1 </dev/null &
PID=$!

# Watchdog: main.js gives up by itself at 50 s; this is the backstop at 56 s.
timed_out=0
for _ in $(seq 1 560); do
  kill -0 "$PID" 2>/dev/null || break
  sleep 0.1
done
if kill -0 "$PID" 2>/dev/null; then
  timed_out=1
  kill -TERM "$PID" 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$PID" 2>/dev/null || break; sleep 0.1; done
  kill -KILL "$PID" 2>/dev/null
fi
wait "$PID" 2>/dev/null

# Any helper process still alive from THIS run carries this run's unique profile path; stop exactly those.
for _ in 1 2 3 4 5 6 7 8 9 10; do
  left="$(pgrep -f -- "$RUN" 2>/dev/null)"
  [ -z "$left" ] && break
  kill -TERM $left 2>/dev/null
  sleep 0.2
done
left="$(pgrep -f -- "$RUN" 2>/dev/null)"
[ -n "$left" ] && kill -KILL $left 2>/dev/null

if [ -s "$RESULT" ]; then
  tr -d '\n' <"$RESULT"; echo
elif [ "$timed_out" = 1 ]; then
  fail "Gave up after 56 seconds and stopped the picture tool."
else
  fail "The picture tool stopped without a result (Electron could not start or crashed)."
fi
[ -n "$SHOT_KEEP_LOG" ] && cp "$RUN/log" "$DIR/last-run.log" 2>/dev/null
rm -rf "$RUN"
exit 0
