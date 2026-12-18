#!/bin/bash
# Rebuild the Agents desktop app from this folder and install it in /Applications.
# Run after changing main.js or build/icon.html:  ~/.claude/vibe/app/build.sh
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:$PATH"
unset ELECTRON_RUN_AS_NODE            # set by some editor shells; it makes Electron run as plain Node

APP_ID="com.agentsapp.agents"
# AGENTS_APP_DEST: where to install (install.sh uses ~/Applications/Agents.app). Otherwise /Applications if writable.
DEST="${AGENTS_APP_DEST:-/Applications/Agents.app}"
[ -n "${AGENTS_APP_DEST:-}" ] || [ -w /Applications ] || DEST="$HOME/Applications/Agents.app"
mkdir -p "$(dirname "$DEST")"

if [ ! -d node_modules/electron/dist ]; then
  npm install --no-audit --no-fund
  node node_modules/electron/install.js
fi

echo "Drawing the icon…"
./node_modules/.bin/electron build/make-icon.js
iconutil -c icns build/Agents.iconset -o build/Agents.icns

echo "Packaging…"
rm -rf dist
./node_modules/.bin/electron-packager . Agents \
  --platform=darwin --arch="$(uname -m | sed 's/x86_64/x64/')" --out=dist --overwrite \
  --icon=build/Agents.icns --app-bundle-id="$APP_ID" \
  --app-category-type=public.app-category.developer-tools \
  --ignore='^/build($|/)' --ignore='^/dist($|/)' --ignore='^/build\.sh$' --prune=true >/dev/null
BUILT="$(ls -d dist/Agents-darwin-*/Agents.app)"
# Renaming and re-iconing breaks Electron's own signature; sign the finished app for this Mac.
codesign --force --deep --sign - "$BUILT" 2>/dev/null
codesign --verify --deep "$BUILT"

if [ "${BUILD_ONLY:-}" = 1 ]; then      # package and sign, but leave the installed app alone
  echo "Built $BUILT"
  exit 0
fi

# Only ever replace our own app.
if [ -e "$DEST" ]; then
  found="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$DEST/Contents/Info.plist" 2>/dev/null || true)"
  if [ "$found" != "$APP_ID" ]; then
    echo "$DEST exists and is a different app ($found); not replacing it." >&2
    exit 1
  fi
fi

was_running=0
if pgrep -f "$DEST/Contents/MacOS/Agents" >/dev/null; then
  was_running=1
  osascript -e "tell application id \"$APP_ID\" to quit" >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do pgrep -f "$DEST/Contents/MacOS/Agents" >/dev/null || break; sleep 0.25; done
fi

rm -rf "$DEST"
ditto "$BUILT" "$DEST"
echo "Installed $DEST"
[ "$was_running" = 1 ] && open -a "$DEST"
exit 0
