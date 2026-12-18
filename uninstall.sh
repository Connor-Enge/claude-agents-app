#!/bin/bash
# Remove the Agents app from this Mac.
#
#   ./uninstall.sh          removes the code, the launcher and the desktop app; keeps all your data
#   ./uninstall.sh --all    also deletes ~/.claude/vibe/ entirely (your data: manager thread, queue, playbook, …)
#
# Quit the Agents app first.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ALL=0
[ "${1:-}" = "--all" ] && ALL=1
APP_ID="com.agentsapp.agents"
VIBE="$HOME/.claude/vibe"

if pgrep -f "$HOME/Applications/Agents.app/Contents/MacOS/Agents" >/dev/null 2>&1 || pgrep -f "^/Applications/Agents.app/Contents/MacOS/Agents" >/dev/null 2>&1; then
  echo "The Agents app is open. Quit it first (Agents menu, Quit), then run this again."
  exit 1
fi

# The server keeps running after the app quits; stop it by its exact process number.
for pid in $(pgrep -f "$HOME/.local/bin/vibe serve" || true); do
  echo "Stopping the app's server (process $pid)."
  kill "$pid" 2>/dev/null || true
done

for app in "$HOME/Applications/Agents.app" "/Applications/Agents.app"; do
  [ -d "$app" ] || continue
  found="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null || true)"
  if [ "$found" = "$APP_ID" ]; then rm -rf "$app"; echo "Removed $app"; else echo "Left $app alone (it is a different app)."; fi
done

if [ "$ALL" = 1 ]; then
  printf 'This deletes %s and everything in it, including all your data. Type yes to go on: ' "$VIBE"
  read -r answer
  [ "$answer" = "yes" ] || { echo "Nothing deleted."; exit 1; }
  rm -rf "$VIBE"
  rm -f "$HOME/.local/bin/vibe"
  echo "Removed $VIBE and the vibe launcher."
  exit 0
fi

while IFS=$'\t' read -r src dest mode; do
  [ -n "$dest" ] && rm -f "$HOME/$dest"
done < "$HERE/tools/manifest.tsv"
rm -rf "$VIBE/app/node_modules" "$VIBE/app/dist" "$VIBE/app/build/Agents.iconset" "$VIBE/app/build/Agents.icns" "$VIBE/app/build/icon-1024.png"
rm -rf "$VIBE/__pycache__" "$VIBE/engines/__pycache__"
rmdir "$VIBE/engines" 2>/dev/null || true
echo "Removed the code and the launcher. Your data is still in $VIBE (run with --all to delete it too)."
echo "If you added the vibe hooks or status line to ~/.claude/settings.json, remove those lines as well."
