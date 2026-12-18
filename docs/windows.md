# Agents on Windows

> **Status: written, NOT yet tested on a real Windows PC.** Everything below was built on a Mac from Microsoft's,
> Anthropic's and Electron's documentation. The Mac version is unchanged. The first time this runs on Windows,
> go through "First run on a real Windows PC: what to check" at the bottom, in order, and note the first step
> that does not look the way it says.

## How it works on Windows (in one minute)

The app has two halves:

1. **The engine**: the small server, the `vibe` launcher, tmux (which keeps each agent's terminal alive), the
   manager, and Claude Code itself. These are built on Linux/Mac features that Windows does not have, so on
   Windows they run inside **WSL 2**, the Linux that Microsoft ships with Windows (Ubuntu by default). They run
   there unchanged, exactly as on a Mac.
2. **The window**: the Agents desktop app is a normal Windows program (`Agents.exe`, in the Start menu). It
   starts the engine inside WSL by itself and shows its page at `http://127.0.0.1:4777`. Windows reaches a
   server in WSL through `localhost` without any setup.

So your agents, their folders and all of the app's data live inside WSL (Linux). The window is on Windows.

## What you need

- Windows 11, or Windows 10 version 2004 or newer.
- WSL 2 with Ubuntu (the installer tells you how to get it if it is missing; it takes one command and a restart).
- Node.js 22.5 or newer **on Windows**, to build the window: `winget install OpenJS.NodeJS.LTS`.
- A Claude plan that includes Claude Code (Pro, Max, Team, Enterprise or Console).

The installer sets up the rest inside Ubuntu for you: Python, tmux and Claude Code.

## Install

1. If you do not have WSL yet:
   1. Click Start, type **PowerShell**, right-click **Windows PowerShell**, pick **Run as administrator**.
   2. Type `wsl --install` and press Enter.
   3. Restart the PC when asked.
   4. Open **Ubuntu** from the Start menu. Pick a Linux user name and a password. Write the password down: the
      installer will ask for it once.
2. Install Node.js on Windows: open PowerShell (normal, not administrator) and run
   `winget install OpenJS.NodeJS.LTS`. Then close PowerShell and open a new one.
3. Put this folder on your PC (for example `C:\Users\<you>\agents-app`), with `git clone` or GitHub's
   **Code, Download ZIP**.
4. In PowerShell, go to the folder: type `cd ` (with a space), drag the folder into the window, press Enter.
5. Run:
   `powershell -ExecutionPolicy Bypass -File .\install.ps1`
   - Restoring the user's setup? Add `-WithData`.
   - To pick the folder your agents work in (inside Linux), add `-Workshop ~/projects` (that is the default).
   - More than one Linux system in WSL? Add `-Distro Ubuntu` (or its name from `wsl -l -v`).
6. Answer its questions. It may ask to install Python, tmux or Claude Code inside Ubuntu (say yes; Linux asks
   for your Linux password, and typing it shows nothing, which is normal). The first build of the window
   downloads Electron and takes a few minutes.
7. At the end it prints what to do next, in numbered steps.

Running `install.ps1` again is safe: it never overwrites or deletes your data, and only replaces code and the app.

## First run

1. If the installer said so, sign in to Claude inside Linux: click Start, open **Ubuntu**, type `claude`, press
   Enter, and follow the sign-in steps in the browser. Type `/exit` when done.
2. Click Start, type **Agents**, open it. The first time, the window says "Starting Agents" for up to about half
   a minute while Linux starts.
3. Windows may ask whether Agents may show notifications. Say yes if you want alerts.
4. Click **New agent**, pick a folder and a starter, and go.
5. Closing the window keeps Agents running in the tray (bottom right, near the clock), the way the Mac app stays
   in the Dock. To quit: right-click the tray icon, **Quit Agents**. Your agents keep running inside Linux.

### Keyboard shortcuts on Windows

Windows uses Ctrl where a Mac uses Cmd, but Ctrl+C, Ctrl+K, Ctrl+J, Ctrl+R and so on mean something to an
agent's terminal. So the app's own shortcuts use **Ctrl+Shift**: Ctrl+Shift+N new agent, Ctrl+Shift+K search and
commands, Ctrl+Shift+J next agent that needs you, Ctrl+Shift+1/2/3 Focus/Wall/History, Ctrl+Shift+I details,
Ctrl+Shift+R reload, F11 full screen. Some hints on the page still show the Mac's ⌘ symbol.

## Where your data lives

Inside Linux, in `~/.claude/vibe/` (manager thread, lined-up messages and their history, standing orders,
settings, playbook, pictures, attachments, logs). From Windows you can browse it in File Explorer: **Linux**,
**Ubuntu**, **home**, your user name, `.claude`, `vibe`. Your agents' project folders are inside Linux too (by
default `~/projects`). Keep projects there rather than on `C:`: Linux tools are much faster on Linux's own disk.

On Windows itself the app keeps only its window positions and which Linux system to use, in
`%APPDATA%\Agents\`.

## Update later

1. Get the new version of this folder (for example `git pull`).
2. Quit Agents: right-click its tray icon, **Quit Agents**.
3. In PowerShell, in this folder, run:
   `powershell -ExecutionPolicy Bypass -File .\install.ps1 -RestartServer`
4. Open Agents again from the Start menu.

## Known limits on Windows (for now)

- **Page pictures are off.** The manager's report cards show no picture of the page an agent made (the Mac
  takes one with a small Electron helper, `brain/shot/`, which needs Electron inside Linux). Everything else on
  the card works. It could later run as the Windows Electron, called from WSL through `cmd.exe`, but that needs
  testing on a real PC first.
- **Only agents running inside WSL are seen.** Claude Code started natively on Windows (in PowerShell, or the
  Claude desktop app) keeps its records on the Windows side, so the app does not list it. Agents started in
  Ubuntu, in Windows Terminal's Ubuntu tab, or in VS Code connected to WSL are listed.
- **Ghostty and Terminal.app features are absent** (they are Mac apps): no "jump to the Ghostty tab", no side
  panes. They are simply not offered.
- **"Bring VS Code forward"** is not available; switch to VS Code yourself.
- **Screenshots an agent took in Claude's scratch folder** (`/tmp/claude-<number>/` on Linux) are not shown in
  the gallery yet; the Mac's scratch folder is a different path.
- **the user's daily checks** (`brain/daily/`) are written for his Mac and are not set up on Windows.
- **Not code-signed.** The app is built on your own PC, so Windows normally does not warn, but some company PCs
  block unsigned programs.
- Windows on ARM: the build picks the ARM version automatically, but it has had even less checking.

## Uninstall

1. Quit Agents (tray icon, **Quit Agents**).
2. In PowerShell, in this folder: `powershell -ExecutionPolicy Bypass -File .\uninstall.ps1`
   It removes the Windows app, its Start-menu entry and the code inside Linux, and keeps your data.
3. To delete your data too: add `-All` (it asks you to type yes).
4. WSL, Ubuntu and Claude Code stay installed. Remove them from Windows Settings, Apps, if you no longer want
   them.

## Why WSL and not "native" Windows

Claude Code itself now runs natively on Windows as well as in WSL. Anthropic's setup page offers both: native
Windows (Git for Windows optional, sandboxing not supported) and WSL 2 (sandboxing supported, "Linux toolchains
or sandboxed command execution") [1]. For Claude Code alone, native is the simpler install.

This app, though, is built on Unix parts that native Windows does not have: tmux to keep every agent's terminal
alive and attachable, Python's `pty`, `termios` and `fcntl` to drive those terminals from the page, Unix signals
to interrupt and stop agents, and `ps` to match agents to terminals. Inside WSL 2 all of that works unchanged,
so WSL is the path that works with this code today.

A native Windows port would need:

1. A replacement for tmux: a small long-lived process per agent that owns a Windows pseudo-console (ConPTY),
   keeps its screen history, and lets the page and other terminals attach and detach.
2. The server's terminal bridge rewritten on ConPTY (for example with the `pywinpty` package) instead of
   `pty`/`termios`/`fcntl`.
3. Interrupt and stop rewritten without Unix signals (Ctrl+C events and process termination on Windows).
4. Process lookups (`ps`, tty names, parent processes) replaced with Windows APIs (for example `psutil`).
5. Paths: Claude Code's records under `%USERPROFILE%\.claude`, Windows path rules everywhere, the launcher
   rewritten as a Windows command.
6. Agents' shell commands: on native Windows Claude Code uses Git Bash or PowerShell [1], so starters and the
   ready-check hook would need Windows versions.

That is a large rewrite of the engine; the WSL path reuses it as is.

## Sources (checked 2026-11-30)

1. Claude Code, Advanced setup, "Set up on Windows" (native vs WSL 2 vs WSL 1; "You install and launch `claude`
   inside the WSL terminal"): https://code.claude.com/docs/en/setup
2. Microsoft, Install WSL (`wsl --install`, administrator PowerShell, restart, Ubuntu by default, Windows 10
   2004+ / Windows 11, `wsl -l -v`): https://learn.microsoft.com/en-us/windows/wsl/install
3. Microsoft, Accessing network applications with WSL ("you can access it from a Windows app ... using
   `localhost`"; NAT is the default; mirrored mode also connects over 127.0.0.1):
   https://learn.microsoft.com/en-us/windows/wsl/networking
4. Microsoft, Advanced settings configuration in WSL (`localhostForwarding`, default true: "ports bound to
   wildcard or localhost in the WSL 2 VM should be connectable from the host via localhost:port";
   `instanceIdleTimeout`, a distro shuts down when idle, which is why the app keeps the server's `wsl.exe`
   running): https://learn.microsoft.com/en-us/windows/wsl/wsl-config
5. Electron, Notifications (Windows needs a Start-menu shortcut with an AppUserModelID; set it with
   `app.setAppUserModelId`): https://www.electronjs.org/docs/latest/tutorial/notifications
6. Electron Packager (Windows `win32` is a supported host and target): https://electron.github.io/packager/main/
7. tmux in WSL: WSL runs an ordinary Linux userland, and Ubuntu ships tmux (`sudo apt install tmux`); nothing
   WSL-specific is needed. Not separately documented by Microsoft; confirmed only on first run (step 4 below).

## First run on a real Windows PC: what to check

Do these in order. Each says what "working" looks like. Stop at the first one that does not match and note
exactly what you saw.

1. **Installer finds WSL.** Running `install.ps1` prints "1. Checking for WSL" and then "Using 'Ubuntu' (WSL 2)."
2. **Installer sees this folder from Linux.** It prints "Linux sees this folder as /mnt/c/Users/...".
3. **Linux tools.** It prints "Python 3.11+, tmux and curl are there." and "Claude Code is installed inside
   Linux." (after offering to install any that were missing).
4. **The engine installs.** install.sh's lines appear, ending with "Done inside WSL. On Windows, open Agents from
   the Start menu". In Ubuntu, `ls ~/.claude/vibe` lists `dashboard.py` and `platform_compat.py`, and
   `tmux -V` prints a version.
5. **The window builds.** "Installed C:\Users\<you>\AppData\Local\Programs\Agents\Agents.exe", then "Added:
   Start menu, Agents." The Start menu has Agents with the rounded terminal icon.
6. **The engine starts from Windows.** Open Agents. Within about 30 seconds "Starting Agents" turns into the
   page. If it stays on "Starting Agents":
   - In Ubuntu: `curl -s http://127.0.0.1:4777/api/ping` should print `{"vibe": true, ...}`. If it prints
     nothing, read `~/.claude/vibe/ui-server.log`.
   - In PowerShell: `curl.exe -s http://127.0.0.1:4777/api/ping` should print the same. If Ubuntu gets an answer
     and Windows does not, localhost forwarding is off: check `%UserProfile%\.wslconfig` for
     `localhostForwarding=false`.
7. **Tray and window.** A tray icon appears by the clock. Closing the window hides it; clicking the tray icon or
   opening Agents from the Start menu brings it back (no second copy opens).
8. **A first agent.** New agent, Blank agent, a folder: its terminal appears in the app with Claude Code inside.
   Typing works; Ctrl+C in the terminal interrupts Claude (it is not taken by the menu).
9. **The engine outlives the window.** Quit Agents from the tray, open it again: the same agent is still listed.
   (`wsl -l --running` in PowerShell shows Ubuntu running in between.)
10. **Alerts.** Let an agent finish while you are in another program: a Windows notification appears, and
    clicking it opens that agent. The taskbar button shows a small red dot while an agent is waiting on you.
11. **Opening things.** Click a file an agent wrote (for example an .html page): it opens in Windows (the
    browser), not an error. "Show in folder" opens File Explorer on it.
12. **Preview pane.** An agent's local page (for example `http://localhost:3000` from a dev server inside Linux)
    shows in the app's preview pane.
13. **`vibe ui` from Linux.** In Ubuntu, `vibe ui` brings the Agents window forward.
14. **Report cards.** In the Manager tab, a report that links a page shows no picture and no error about pictures.
