"""What every engine adapter shares: the per-session state the app draws from, and the engine-independent
ways of reading text (links, pictures and pages an agent pointed to, timestamps).

An adapter's read() fills the state dict that new_scan() makes; see README.md for every field."""
import calendar
import collections
import os
import re
import time
import urllib.parse
from pathlib import Path

HOME = str(Path.home())


# ---------------------------------------------------------------- reading a transcript
def stamp(text):
    """Seconds since 1970 for a transcript timestamp like 2026-11-24T04:25:01.548Z, or 0."""
    try:
        return calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return 0



EVENTS_PER_TURN, TURNS_WITH_EVENTS = 300, 12      # step-by-step detail is kept for the latest replies only: it is bulky


# Things an agent looked at or pointed to without writing them with its own file tool: screenshots it
# took and then read, and pages or pictures it named in a reply (`like/this.html`).
SEEN_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".html", ".htm", ".pdf")
NAMED = re.compile(r"`([^`\n]{3,300}\.(?:html?|png|jpe?g|gif|webp|avif|pdf))`", re.I)


def see(st, path, cwd=""):
    path = path.strip()
    if path.startswith("~/"):
        path = HOME + path[1:]
    elif not path.startswith("/"):
        if not cwd:
            return
        path = os.path.join(cwd, path)
    path = os.path.normpath(path)
    if path in st["seen"]:
        st["seen"].remove(path)
    st["seen"].append(path)
    del st["seen"][:-80]



LINK = re.compile(r"\[([^\]\n]{1,140})\]\((https?://[^\s)]+)\)|(https?://[^\s<>\"'`)\]]+[^\s<>\"'`)\].,;:!?*])")


def link_kind(url):
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "0.0.0.0"):
        return "local"
    if host == "github.com" and re.search(r"/pull/\d+", u.path):
        return "pr"
    if host == "claude.ai" and "artifact" in u.path:
        return "artifact"
    if host.endswith("atlassian.net"):
        return "ticket" if "/browse/" in u.path else "doc"
    if host.endswith("slack.com"):
        return "slack"
    if host.endswith(".vercel.app") \
            or host.endswith(".railway.app"):
        return "preview"
    if host.endswith("figma.com"):
        return "design"
    if host in ("docs.google.com", "drive.google.com") or host.endswith("notion.so") or host.endswith("granola.ai"):
        return "doc"
    return "web"


def link_label(url):
    u = urllib.parse.urlsplit(url)
    m = re.search(r"/pull/(\d+)", u.path)
    if u.hostname == "github.com" and m:
        return f"PR #{m.group(1)} · {u.path.strip('/').split('/')[1] if u.path.count('/') > 2 else ''}".strip(" ·")
    m = re.search(r"/browse/([A-Z][A-Z0-9]+-\d+)", u.path)
    if m:
        return m.group(1)
    tail = u.path.rstrip("/").split("/")[-1] if u.path.strip("/") else ""
    host = (u.netloc or "").replace("www.", "")
    return (host + (" / " + urllib.parse.unquote(tail)[:40] if tail else "")) or url



def model_name(mid):
    """claude-fable-5-2 -> Fable 5.2"""
    parts = [p for p in str(mid or "").replace("claude-", "").split("-") if p and not (p.isdigit() and len(p) == 8)]
    if not parts:
        return ""
    return parts[0].capitalize() + (" " + ".".join(parts[1:]) if len(parts) > 1 else "")



def new_scan():
    return {"offset": 0, "said": "", "files": [], "turns": collections.deque(maxlen=60), "cur": None, "seq": 0,
            "links": collections.OrderedDict(), "pulse": {}, "now": "", "now_at": 0, "asked": "", "asked_at": 0, "origin": "",
            "ctx": 0, "out": 0, "model": "", "effort": "", "steps": 0, "prompts": 0, "helpers": 0, "title": "", "seen": []}


def reset(st):
    """Start a session's state again from nothing (its conversation file was replaced or got shorter)."""
    st.clear()
    st.update(new_scan())


def close_turn(st):
    cur = st["cur"]
    if cur and (cur["text"] or cur["steps"]):
        cur.pop("open", None)
        st["turns"].append(cur)
        for old in [t for t in st["turns"] if t.get("events")][:-TURNS_WITH_EVENTS]:
            old.pop("events", None)
            old["lean"] = True
    st["cur"] = None
