#!/bin/bash
# Install (or update) the Agents app on this Mac, or inside Linux / WSL on Windows, from this folder.
# (On Windows, run install.ps1 in PowerShell instead: it runs this script inside WSL for you.)
#
#   ./install.sh                       code, then build the desktop app into ~/Applications/Agents.app (Mac only)
#   ./install.sh --no-app              code only, skip building the desktop app
#   ./install.sh --with-data           also put the saved data from data/ in place (only files that are missing)
#   ./install.sh --workshop <folder>   the folder your agents work in, saved in ~/.claude/vibe/config.json
#                                      (only used when that file does not exist yet)
#   ./install.sh --restart-server      stop the app's running server afterwards, so the new code is used
#
# Safe to run again: data files are never overwritten or deleted, and every code file it replaces is copied
# first into ~/.claude/vibe/backup-before-install-<date and time>/.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
unset ELECTRON_RUN_AS_NODE

NO_APP=0; WITH_DATA=0; RESTART=0; WORKSHOP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --no-app) NO_APP=1 ;;
    --with-data) WITH_DATA=1 ;;
    --restart-server) RESTART=1 ;;
    --workshop) shift; WORKSHOP="${1:-}"; [ -n "$WORKSHOP" ] || { echo "--workshop needs a folder." >&2; exit 2; } ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

say() { printf '%s\n' "$*"; }
problems=()

# ------------------------------------------------------------------ what this computer needs
OS="$(uname -s)"
IS_WSL=0
if [ "$OS" = "Linux" ] && { [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; }; then IS_WSL=1; fi
case "$OS" in
  Darwin) ;;
  Linux)
    if [ "$NO_APP" = 0 ]; then
      if [ "$IS_WSL" = 1 ]; then
        say "Inside WSL the desktop app is a Windows program, built by install.ps1 on the Windows side. Installing the code only."
      else
        say "The desktop app is built on a Mac (or by install.ps1 on Windows). On Linux, installing the code only."
      fi
      NO_APP=1
    fi ;;
  *) say "This app runs on a Mac, or inside Linux (including WSL on Windows). This computer reports: $OS"; exit 1 ;;
esac

# How to get a missing tool on this system.
if [ "$OS" = "Darwin" ]; then
  if ! command -v brew >/dev/null 2>&1; then
    BREW_HINT="First install Homebrew (see https://brew.sh), then: "
  else
    BREW_HINT=""
  fi
  HINT_PYTHON="${BREW_HINT}brew install python"; HINT_NODE="${BREW_HINT}brew install node"; HINT_TMUX="${BREW_HINT}brew install tmux"
elif command -v apt-get >/dev/null 2>&1; then
  HINT_PYTHON="sudo apt update && sudo apt install -y python3   (Ubuntu 24.04 or newer has 3.11+; older Ubuntu needs an upgrade)"
  HINT_NODE="sudo apt install -y nodejs"; HINT_TMUX="sudo apt update && sudo apt install -y tmux"
else
  HINT_PYTHON="install python3 with your system's package manager"; HINT_NODE="install nodejs with your system's package manager"
  HINT_TMUX="install tmux with your system's package manager"
fi

if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  :
else
  problems+=("Python 3.11 or newer is missing. $HINT_PYTHON")
fi

if [ "$NO_APP" = 0 ]; then
  if command -v node >/dev/null 2>&1 && node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>22||(a===22&&b>=5)?0:1)'; then
    :
  else
    problems+=("Node.js 22.5 or newer is missing (needed to build the desktop app). $HINT_NODE")
  fi
fi

command -v tmux >/dev/null 2>&1 || problems+=("tmux is missing (it keeps each agent's terminal alive). $HINT_TMUX")

if ! command -v claude >/dev/null 2>&1; then
  problems+=("The claude command (Claude Code) is missing. Install it with: curl -fsSL https://claude.ai/install.sh | bash   then run: claude   once to sign in")
fi

if [ ${#problems[@]} -gt 0 ]; then
  say "Before installing, this computer needs:"
  for p in "${problems[@]}"; do say "  - $p"; done
  say "Then run ./install.sh again."
  exit 1
fi

# ------------------------------------------------------------------ copy the code
VIBE="$HOME/.claude/vibe"
STAMP="$(date +%Y-%m-%d-%H%M%S)"
BACKUP="$VIBE/backup-before-install-$STAMP"
mkdir -p "$VIBE" "$HOME/.local/bin"
added=0; updated=0; same=0

while IFS=$'\t' read -r src dest mode; do
  [ -n "$src" ] || continue
  from="$HERE/$src"; to="$HOME/$dest"
  if [ -f "$to" ] && cmp -s "$from" "$to"; then
    chmod "$mode" "$to"; same=$((same + 1)); continue
  fi
  if [ -e "$to" ]; then
    mkdir -p "$BACKUP/$(dirname "$dest")"
    cp -p "$to" "$BACKUP/$dest"
    updated=$((updated + 1))
  else
    added=$((added + 1))
  fi
  mkdir -p "$(dirname "$to")"
  cp "$from" "$to.installing.$$"
  chmod "$mode" "$to.installing.$$"
  mv -f "$to.installing.$$" "$to"
done < "$HERE/tools/manifest.tsv"

say "Code: $added added, $updated replaced, $same already up to date."
if [ -d "$BACKUP" ]; then
  cat > "$BACKUP/restore.sh" <<'RESTORE'
#!/bin/bash
# Put back the files this install replaced, then stop the app's server so the old code is used when Agents reopens.
# Quit Agents first. Run:  bash restore.sh
set -euo pipefail
cd "$(dirname "$0")"
find . -type f ! -name restore.sh -print0 | while IFS= read -r -d '' f; do
  rel="${f#./}"; mkdir -p "$HOME/$(dirname "$rel")"; cp -p "$f" "$HOME/$rel"; echo "Put back ~/$rel"
done
for pid in $(pgrep -f "$HOME/.local/bin/vibe serve" || true); do
  echo "Stopping the app's server (process $pid)."; kill "$pid" 2>/dev/null || true
done
echo "Done. Open Agents again. (The desktop app itself is rebuilt only by install.sh.)"
RESTORE
  chmod +x "$BACKUP/restore.sh"
  say "The replaced files were copied first to: $BACKUP"
  say "To undo this update: quit Agents, then run:  bash \"$BACKUP/restore.sh\""
fi

# Seeds: put in place only if missing, never replaced.
if [ ! -e "$VIBE/commands.json" ]; then
  cp "$HERE/server/commands.json" "$VIBE/commands.json"
  say "Added the starter list of / commands (commands.json)."
fi

if [ ! -e "$VIBE/config.json" ]; then
  if [ -z "$WORKSHOP" ] && [ -f "$BACKUP/.local/bin/vibe" ]; then
    # Updating an older launcher that had its workshop folder written into it: keep using that folder.
    WORKSHOP="$(python3 - "$BACKUP/.local/bin/vibe" <<'EOF'
import re, sys
m = re.search(r'WORKSHOP = Path\(os\.environ\.get\("VIBE_HOME"\) or HOME / "([^"]+)"\)', open(sys.argv[1]).read())
print("~/" + m.group(1) if m else "")
EOF
)"
  fi
  python3 - "$VIBE/config.json" "${WORKSHOP:-~/Documents}" <<'EOF'
import json, os, sys
path, workshop = sys.argv[1], sys.argv[2]
home = os.path.expanduser("~")
if workshop.startswith(home + "/"):
    workshop = "~" + workshop[len(home):]
json.dump({"workshop": workshop, "models": {"read": "sonnet", "reply": "sonnet", "phone": "sonnet"}}, open(path, "w"), indent=2)
open(path, "a").write("\n")
EOF
  say "Created ~/.claude/vibe/config.json (workshop folder: ${WORKSHOP:-~/Documents})."
fi

# ------------------------------------------------------------------ saved data (only what is missing)
if [ "$WITH_DATA" = 1 ]; then
  if [ ! -d "$HERE/data" ]; then
    say "There is no data/ folder here, so no data was put in place."
  else
    put=0; kept=0
    while IFS= read -r -d '' f; do
      rel="${f#"$HERE/data/"}"
      to="$VIBE/$rel"
      if [ -e "$to" ]; then kept=$((kept + 1)); continue; fi
      mkdir -p "$(dirname "$to")"
      cp -p "$f" "$to"
      chmod 600 "$to"
      put=$((put + 1))
    done < <(find "$HERE/data" -type f ! -name '.DS_Store' -print0)
    say "Data: $put file(s) put in place, $kept already there and left untouched."
  fi
fi

# ------------------------------------------------------------------ the desktop app
if [ "$NO_APP" = 0 ]; then
  say "Installing the desktop app's parts (this downloads Electron the first time; a few minutes)…"
  (cd "$VIBE/app" && npm ci --no-audit --no-fund)
  say "Building the desktop app…"
  (cd "$VIBE/app" && AGENTS_APP_DEST="$HOME/Applications/Agents.app" ./build.sh)
fi

# ------------------------------------------------------------------ the running server
if [ "$RESTART" = 1 ]; then
  pids="$(pgrep -f "$HOME/.local/bin/vibe serve" || true)"
  if [ -n "$pids" ]; then
    for pid in $pids; do
      say "Stopping the app's server (process $pid) so it restarts with the new code."
      kill "$pid" 2>/dev/null || true
    done
  else
    say "The app's server was not running."
  fi
elif pgrep -f "$HOME/.local/bin/vibe serve" >/dev/null 2>&1; then
  say "Note: the app's server is still running the old code. To switch, quit Agents and run: ./install.sh --no-app --restart-server"
fi

say ""
if [ "$IS_WSL" = 1 ]; then
  say "Done inside WSL. On Windows, open Agents from the Start menu (install.ps1 sets it up); it starts the server here by itself."
elif [ "$OS" = "Linux" ]; then
  say "Done. Start the server with:  vibe serve   then open http://127.0.0.1:4777/ in a browser."
else
  say "Done. Open the app with:  env -u ELECTRON_RUN_AS_NODE open -a \"$HOME/Applications/Agents.app\""
fi
if ! grep -q "vibe _status" "$HOME/.claude/settings.json" 2>/dev/null; then
  say "Optional: to see each agent's cost and model, add the status line from README.md (\"Optional: hooks\") to ~/.claude/settings.json."
fi
