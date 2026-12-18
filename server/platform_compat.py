"""What differs between a Mac and Linux, including Linux inside Windows (WSL).

The server (dashboard.py) and the launcher (vibe) were written for a Mac. On Windows they run unchanged
inside WSL 2, and the few things that would reach for a Mac-only command come here instead:

- opening a file or showing it in its folder (`open`, `open -R`, `open -t` on a Mac),
- opening a web address,
- opening the Windows desktop app from inside WSL (`vibe ui`),
- whether page pictures (brain/shot, an Electron app) can be taken here.

On a Mac every function here returns False and does nothing, so the callers fall through to their
original Mac code and nothing about the Mac changes. Standard library only.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def _is_wsl():
    if not IS_LINUX:
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


IS_WSL = _is_wsl()

# Page pictures need the Electron runtime inside this system. On a Mac it is the desktop app's own copy;
# inside WSL there is none (the desktop app is a Windows program), so the picture step is skipped and
# report cards in the Manager tab simply show no picture.
SHOTS = IS_MAC

# Where install.ps1 records the Windows desktop app, so `vibe ui` inside WSL can open it.
WINDOWS_APP = Path.home() / ".claude/vibe/windows-app.json"


def _run(cmd, cwd=None):
    """Start a command and wait briefly; True if it could be started at all."""
    try:
        subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=15)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def windows_path(path):
    """A WSL path as Windows sees it (for example \\\\wsl.localhost\\Ubuntu\\home\\you\\file.html)."""
    try:
        p = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, timeout=10)
        return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# Windows programs started from WSL complain when the current folder is a Linux one; start them from C:.
_WIN_CWD = "/mnt/c" if os.path.isdir("/mnt/c") else None


def _ps_quote(text):
    return "'" + str(text).replace("'", "''") + "'"


def _start_program(exe, args=()):
    """Start a Windows program through PowerShell's Start-Process (quoting through cmd.exe from WSL is unreliable)."""
    cmd = "Start-Process -FilePath " + _ps_quote(exe)
    if args:
        cmd += " -ArgumentList " + ",".join(_ps_quote(a) for a in args)
    return _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd], cwd=_WIN_CWD)


def open_path(path, reveal=False, text=False):
    """Open a file (or show it in its folder with reveal=True; in a text editor with text=True).
    False on a Mac: the caller then uses `open` exactly as before."""
    if IS_MAC:
        return False
    path = str(path)
    if IS_WSL:
        win = windows_path(path)
        if not win:
            return False
        if reveal:
            return _run(["explorer.exe", "/select," + win], cwd=_WIN_CWD)    # explorer always answers 1; that is normal
        if text:
            return _run(["notepad.exe", win], cwd=_WIN_CWD)
        if shutil.which("wslview"):
            return _run(["wslview", path])
        return _run(["explorer.exe", win], cwd=_WIN_CWD)
    opener = shutil.which("xdg-open")
    if not opener:
        return False
    return _run([opener, os.path.dirname(path) if reveal else path])


def open_url(url):
    """Open a web address in the default browser. False on a Mac (the caller keeps its own way)."""
    if IS_MAC:
        return False
    if IS_WSL:
        if shutil.which("wslview"):
            return _run(["wslview", url])
        return _run(["explorer.exe", url], cwd=_WIN_CWD)      # opens the default browser
    opener = shutil.which("xdg-open")
    return bool(opener) and _run([opener, url])


def open_windows_app(background=False):
    """Inside WSL: open the Agents desktop app on the Windows side (it starts this server itself through
    wsl.exe). False when not in WSL or when the app was not installed by install.ps1."""
    if not IS_WSL:
        return False
    try:
        exe = str(json.loads(WINDOWS_APP.read_text(encoding="utf-8-sig")).get("exe") or "")      # written from Windows; may start with a BOM
    except (OSError, ValueError, AttributeError):
        return False
    if not exe.lower().endswith(".exe"):
        return False
    return _start_program(exe, ["--background"] if background else [])


def describe():
    """One line for logs: which kind of system this is."""
    return "mac" if IS_MAC else "wsl" if IS_WSL else "linux" if IS_LINUX else sys.platform
