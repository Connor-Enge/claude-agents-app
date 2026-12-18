"""A tiny pretend engine, used only by the tests, to prove a second kind of agent program plugs in with no
change to the core. Its files, inside an account's home folder:

  live/<pid>.json      one per running session: {"pid", "sid", "cwd", "title", "busy"}
  chats/<sid>.jsonl    the conversation, one line per message: {"who": "you" | "agent", "text", "at"}
"""
import json
import os
import shlex
from pathlib import Path

from engines import common

NAME = "fake"
LABEL = "Pretend"
FEATURES = set()          # no live questions, no side questions, no / commands, no remote control, no cost
host = None


def _home(account):
    return Path(os.path.expanduser(account["home"]))


def sessions(account):
    recs = []
    for f in (_home(account) / "live").glob("*.json"):
        try:
            s = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if host.alive(s["pid"]):
            recs.append(s)
    found = host.locate([s["pid"] for s in recs])
    out = []
    for s in recs:
        dev, term, pane = found.get(s["pid"], ("", None, ""))
        out.append({"pid": s["pid"], "sid": s["sid"], "kind": "interactive", "title": s["title"],
                    "group": "working" if s.get("busy") else "waiting", "label": "working" if s.get("busy") else "waiting for you",
                    "age": 1000.0, "cwd": s["cwd"], "dev": dev, "term": term[0] if term else "", "where": "this app" if pane else "another app",
                    "tmux": pane, "bg": False})
    return out


def start_command(account, label, cwd, prompt_file=None, resume=None, fork=False, extra=""):
    cmd = f"FAKE_HOME={shlex.quote(str(_home(account)))} fake-agent --name {shlex.quote(label)}"
    if resume:
        cmd += f" --resume {shlex.quote(resume)}" + (" --copy" if fork else "")
    if extra:
        cmd += " " + extra
    if prompt_file:
        cmd += f" --first-message-file {shlex.quote(str(prompt_file))}"
    return cmd


def rules_option(path):
    return ""             # it can't take working rules


def transcript_path(account, sid):
    p = _home(account) / "chats" / f"{sid}.jsonl"
    return p if p.exists() else None


def read(path, st):
    if not path:
        return st
    size = os.path.getsize(path)
    if size < st["offset"]:
        common.reset(st)
    with open(path, "rb") as f:
        f.seek(st["offset"])
        data = f.read()
    end = data.rfind(b"\n") + 1
    st["offset"] += end
    for raw in data[:end].splitlines():
        m = json.loads(raw)
        st["seq"] += 1
        if m["who"] == "you":
            st["turns"].append({"id": st["seq"], "role": "you", "text": m["text"], "at": m["at"], "images": 0})
            st["asked"], st["asked_at"], st["prompts"] = m["text"], m["at"], st["prompts"] + 1
        else:
            st["turns"].append({"id": st["seq"], "role": "agent", "text": m["text"], "notes": [], "tools": {}, "steps": 0,
                                "at": m["at"], "end": m["at"], "stopped": False})
            st["said"] = m["text"]
            for hit in common.LINK.finditer(m["text"]):
                url = hit.group(2) or hit.group(3)
                st["links"][url] = {"url": url, "kind": common.link_kind(url), "at": m["at"], "label": common.link_label(url)}
    return st


def history(account):
    out = []
    for p in (_home(account) / "chats").glob("*.jsonl"):
        lines = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
        first = next((m["text"] for m in lines if m["who"] == "you"), "")
        out.append({"sid": p.stem, "title": "", "cwd": str(Path.home()), "first": first, "last_prompt": "", "cost": None,
                    "last": p.stat().st_mtime, "size": p.stat().st_size, "via": "fake", "place": "~", "hay": first.lower()})
    return out
