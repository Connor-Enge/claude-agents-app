#!/bin/bash
# Put this checkout's code into the live app and restart its server, safely:
#   back up the message queue, install (code only), stop the old server by its exact pid,
#   wait for the app to start a new one, and if it does not come back healthy, restore the backup.
# Run from anywhere: /bin/bash tools/dev/upgrade-live.sh
set -u
cd "$(dirname "$0")/../.." || exit 1
LIVE="$HOME/.claude/vibe"
[ -f "$LIVE/queue.json" ] && cp "$LIVE/queue.json" "$LIVE/queue.json.before-upgrade"
./install.sh --no-app >/dev/null || { echo "install failed"; exit 1; }
B=$(ls -dt "$LIVE"/backup-before-install-* 2>/dev/null | head -1)
echo "backup: $B"
OLD=$(pgrep -f '/.local/bin/vibe serve$' | head -1)
echo "old server: ${OLD:-none}"
[ -n "$OLD" ] && kill "$OLD"
for i in $(seq 1 40); do
  sleep 1
  NEW=$(pgrep -f '/.local/bin/vibe serve$' | head -1)
  if [ -n "$NEW" ] && [ "$NEW" != "$OLD" ]; then
    PORT=$(python3 -c "import json;print(json.load(open('$LIVE/.key')).get('port',4777))" 2>/dev/null || echo 4777)
    if curl -s "http://127.0.0.1:$PORT/api/ping" | grep -q '"vibe": true'; then
      echo "HEALTHY after ${i}s | new server: $NEW"
      exit 0
    fi
  fi
done
echo "NOT HEALTHY: restoring $B"
[ -n "$B" ] && [ -x "$B/restore.sh" ] && /bin/bash "$B/restore.sh"
exit 1
