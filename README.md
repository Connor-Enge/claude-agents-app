# Agents

A Mac app (and, new and not yet tested, a Windows app: see "Windows" below) for running and steering many Claude Code agents at once. It shows every agent you have running, what each one is doing, what it said last and what it made (pages, files, pictures), lets you answer, line up messages, interrupt or close them, and has a **Manager** tab: one thread where a manager reads each agent that stops, answers routine things the way you told it to, and brings everything else to you with ready answers to click.

Nothing in this repository is anyone's personal data: no sign-ins, keys, answers or history. Everything the app learns about how you work stays on your own Mac, in `~/.claude/vibe/`. You sign in with your own Claude (and, if you want them, Codex or Gemini) accounts.

## What the parts are

| Folder | What it is | Where it goes on the Mac |
|---|---|---|
| `server/` | The engine: a small web server that only this Mac can reach (`dashboard.py`), the page it shows (`ui/`), the command the manager uses to act on agents (`agentctl`), the terminal settings agents run in (`tmux.conf`) and a starter list of `/` commands | `~/.claude/vibe/` |
| `launcher/vibe` | The `vibe` command: starts agents, opens the app, starts the server, and (optionally) feeds the status line | `~/.local/bin/vibe` |
| `app/` | The desktop app (an Electron window around the page) and its build script | built into `~/Applications/Agents.app` |
| `brain/` | The manager's optional tools: `build.py` (collects your past answers, free), `distill.py` (writes the playbook, paid), `backtest.py` (measures the manager, paid), `ledger.py` (decision record, paid), `shot/` (takes pictures of pages) | `~/.claude/vibe/brain/` |
| `tools/` | The install list and test helpers | stays in this folder |
| `install.ps1`, `uninstall.ps1`, `app/build-win.ps1`, `app/win.js`, `server/platform_compat.py` | The Windows side: installer, uninstaller, the Windows build of the desktop app, what the app does differently on Windows, and what the server and launcher do differently outside a Mac | see `docs/windows.md` |

## What you need

- A Mac.
- [Homebrew](https://brew.sh), then: `brew install python node tmux`
  (Python 3.11 or newer, Node.js 22.5 or newer, tmux).
- Claude Code: `curl -fsSL https://claude.ai/install.sh | bash`, then run `claude` once and sign in.
- Optional: Ghostty (the app can also show agents running there), `gh` (pull request status), `fzf` (the terminal board).

The installer checks all of this and tells you what is missing.

## Install

1. Open Terminal.
2. Go to this folder: `cd` followed by a space, then drag the folder into the Terminal window, then press Return.
3. Run: `./install.sh`
   - To choose the folder your agents work in by default, add `--workshop "~/Documents/My Projects"` (any folder).
4. Wait. The first time it downloads the parts of the desktop app (a few minutes) and builds `Agents.app` in your `~/Applications` folder.
5. Open the app: `env -u ELECTRON_RUN_AS_NODE open -a ~/Applications/Agents.app` (or double-click it in Finder, `~/Applications`).

To install only the code without building the app, run `./install.sh --no-app`.

## Windows

> Written but **not yet tested on a real Windows PC**. Full guide, known limits and a first-run checklist: [`docs/windows.md`](docs/windows.md).

On Windows the engine (server, launcher, tmux, agents, Claude Code) runs inside WSL 2, Windows' built-in Linux, exactly as on a Mac; the window is a normal Windows app that starts it there. Your data lives inside Linux, in `~/.claude/vibe/`.

1. If you don't have WSL: open PowerShell as administrator, run `wsl --install`, restart, then open Ubuntu once and pick a Linux user name and password.
2. In a normal PowerShell: `winget install OpenJS.NodeJS.LTS`, then open a new PowerShell window.
3. Go to this folder (`cd `, drag the folder in, Enter) and run: `powershell -ExecutionPolicy Bypass -File .\install.ps1`.
4. Do what it prints at the end: sign in to Claude inside Ubuntu (`claude`), then open **Agents** from the Start menu.

Update: quit Agents from its tray icon, `git pull`, run `install.ps1 -RestartServer`. Uninstall: `uninstall.ps1` (keeps your data; `-All` deletes it).

## First run

1. Open Agents. It starts its own server; the window says "Starting Agents" for a moment.
2. macOS may ask whether Agents may send notifications. Say yes if you want alerts.
3. Click **New agent**, pick a folder and a starter, and go. The agent runs in its own terminal inside the app.
4. Optional: add the hooks below so the app also shows cost and model for every session, and opens itself when you start `claude` in Ghostty.

### Optional: hooks

Add these to `~/.claude/settings.json` (merge them with what is already there; ask Claude to do it for you if you prefer):

```json
"statusLine": { "type": "command", "command": "~/.local/bin/vibe _status" },
"hooks": {
  "SessionStart": [ { "hooks": [ { "type": "command", "command": "\"$HOME/.local/bin/vibe\" _autoview", "timeout": 30, "async": true } ] } ]
}
```

There is also a hook that holds `gh pr create` until a "ready" check has passed (`vibe _gate`); it only makes sense if you use a `ready` skill.

## Update later

1. Get the new version of this folder (for example `git pull`).
2. Quit Agents (Agents menu, Quit).
3. Run `./install.sh --restart-server`. It replaces only code, copies each replaced file first into `~/.claude/vibe/backup-before-install-<date and time>/`, rebuilds the app, and stops the old server so the new one starts.
4. Open Agents again.

Running the installer twice in a row is safe: the second run changes nothing.

## Your data

Everything the app records lives in `~/.claude/vibe/` on your Mac, never in the code folders: the manager thread, lined-up messages and their history, standing orders, the manager's settings, the past-answers library, the playbook, the working rules, the record of answers, pictures, attachments and logs.

- `./install.sh` never overwrites or deletes any of it.

## Settings file

`~/.claude/vibe/config.json` (the installer creates it the first time; see `config.example.json`):

```json
{
  "workshop": "~/Documents",
  "models": { "read": "sonnet", "reply": "sonnet", "phone": "sonnet" }
}
```

- `workshop`: the folder agents work in unless you pick another one. `VIBE_HOME`, if set, wins.
- `models`: which Claude model the manager uses.
  - `read`: reading each agent that stops, checking a page picture, and the optional watch.
  - `reply`: when you type to the manager in its thread.
  - `phone`: the phone session (see below).

  Which model names work depends on your Claude plan or account. If the file or a line is missing, `sonnet` is used, exactly as before.

The app reads this file when its server starts, so after a change quit Agents and run `./install.sh --no-app --restart-server` (or restart the Mac).

## Several accounts

If you pay for more than one Claude plan (say a work account and a personal one), the app can run agents on all of them and the manager looks after all of them the same way.

1. Open **Settings**. The **Accounts** group lists your accounts and whether each is signed in. At first there is one, "Default": the Claude you already signed in to.
2. Type a name for the new account (for example "Personal") and press **Add account**. Leave "Same settings as Default" ticked to copy your settings and your CLAUDE.md, so agents there behave the same.
3. Press **Sign in** next to it. A terminal opens in the app with Claude's own sign-in; finish it there. The account then shows as signed in.
4. From then on the **New agent** dialog asks which plan an agent should run on, and every agent shows its plan beside its name. History, reopening, "Continue it here" and "Move it here" all use the right account by themselves.
5. **The manager runs on** (in the same group) chooses which account pays for the manager's own reading and replies.

Good to know:

- Each account keeps its own sign-in, settings, memory and conversations in its own folder, `~/.claude-accounts/<name>/`. "Default" stays `~/.claude`.
- **Remove** only takes an account off the list. Its folder and conversations stay on the Mac. An account with agents still running can't be removed until they are closed.
- With one account, nothing about the app changes: no plan picker, no plan labels.
- The list is saved in `~/.claude/vibe/accounts.json`.
- Other agent programs plug in the same way (how is written down in `server/engines/README.md`). Codex and Gemini are there today.

### Codex accounts

OpenAI's Codex can run agents too, side by side with Claude, and the manager (which stays on a Claude account) reads, answers and lines up messages for Codex agents the same way.

1. In **Settings → Accounts**, type a name, pick **Codex** in the box next to it, and press **Add account**. Leave "Same settings as …" ticked to copy your Codex settings (`~/.codex/config.toml`, which says which model and provider to use, and `AGENTS.md`) into the new account's folder.
2. If you use Codex through AWS (Bedrock), the account shows as signed in while your AWS sign-in is valid; when it runs out, sign in to AWS again as usual (`aws sso login`). Otherwise press **Sign in** for Codex's own sign-in.
3. Choose the Codex account in the **New agent** dialog. Its agents show the account's name beside their own, like any other.

What is different for a Codex agent: there are no answer buttons for its multiple-choice screens (answer those in its terminal; the app says "needs an answer in its terminal" and holds anything lined up), no side questions, no `/` command menu, no phone (Remote Control) and no cost (Codex counts tokens, not dollars). The app starts Codex without its shared background server (`--no-daemon`), so each agent's conversation is matched to it exactly. A Codex you start yourself in another terminal is listed too, matched to its conversation by folder and start time.

### Gemini accounts

Google's Gemini CLI (for a Google AI plan) can run agents too, and the manager (still on a Claude account) reads, answers and lines up messages for Gemini agents the same way.

1. Install it once: `npm install -g @google/gemini-cli`.
2. In **Settings → Accounts**, type a name, pick **Gemini** in the box next to it, and press **Add account**. The first Gemini account is Gemini's usual folder, `~/.gemini`; more go in `~/.claude-accounts/<name>/`, each with its own Google sign-in.
3. Press **Sign in**: Gemini's own screens open in a terminal in the app ("trust this folder?", then how to sign in).
4. Choose the Gemini account in the **New agent** dialog.

What is different for a Gemini agent: no answer buttons for its approval questions ("Apply this change?": answer those in its terminal; the app says "needs an answer in its terminal" and holds anything lined up), no side questions, no `/` command menu, no phone and no cost, and the app's working rules are not given to it (Gemini has no clean way to add them for one agent). Not yet tried with a real Google account; details and a first-run checklist are in `docs/gemini.md`.

## What costs money

Everything the app shows is free. These parts run Claude and are billed to your Claude plan or account:

- **Manager reads**: one short read each time an agent stops and waits for you; about $0.03 each with Sonnet (measured on 2026-11-30). The Manager header shows reads and cost today.
- **Typing to the manager**: one full Claude run per message (more than a read, because it can act on agents).
- **Page pictures**: one extra short read for each report that links a page.
- **Phone alerts**: a Sonnet session that stays open; each alert is a short turn in it.
- **Watch** (off unless you set up a rule): one Sonnet run per check.
- **Brain tools** (only when you run them yourself): `build.py` is free; `distill.py` cost about $6 for one person's full history with Opus; the full backtest cost about $68; `ledger.py` stops at its `--budget` (default $150).

## Phone alerts

When a question waits for you and you are away from the app, the manager can send it to your phone through Claude Code's Remote Control.

1. Remote Control needs Claude Code signed in with a claude.ai account (not an API key).
2. Install the Claude app on your phone and sign in with the same account.
3. In the Manager tab, switch on **Alert my phone**.
4. The first alert starts a session called "Agents manager"; it appears in the Claude phone app's Code tab. Answer there with the numbers of the answers or your own words.

Slack and meeting connectors are optional. They are only used by features that are off by default (watch rules).

## Known problems

- **The app opens and closes at once.** Some editor terminals (VS Code's) set `ELECTRON_RUN_AS_NODE`, which makes any Electron app quit silently. Open it with `env -u ELECTRON_RUN_AS_NODE open -a ~/Applications/Agents.app`, or from Finder.
- **The manager's know-how starts empty.** It learns from you: your standing orders (Manager tab, Rules & record), and, if you run them, the brain tools that read your own past answers to agents (`brain/build.py`, then `brain/distill.py`).
- **New agents die after about 90 seconds with "Can't read the current directory (EINTR)"** and `claude` hangs in Terminal while VS Code still works. macOS's privacy-permission service is jammed. Only restarting the Mac fixes it.
- **The app's server keeps running after you quit the app.** That is on purpose (your agents keep running). After updating, use `--restart-server` as described above.
- **Never type `/model <name>` into an agent**: Claude Code saves it as your default for every new session. The app only opens the model picker.

## Undo or uninstall

- Undo an update: quit Agents, then run `bash ~/.claude/vibe/backup-before-install-<date and time>/restore.sh` (the installer prints the exact line). It puts back the files that update replaced and stops the server; then open Agents again. If the update also rebuilt the desktop app, the older app is not restored (the server and page are what change most).
- Uninstall: quit Agents, then run `./uninstall.sh`. It removes the code, the `vibe` command and the app, and keeps your data.
- Remove everything including your data: `./uninstall.sh --all` (it asks you to type yes).
- If you added the hooks or status line, remove those lines from `~/.claude/settings.json`.
