"""Accounts: the plans the app runs agents on. Each is {id, name, engine, home}: the engine is which agent
program (see engines/), and home is that program's own settings folder, where its sign-in, sessions and
conversations live. Saved in ~/.claude/vibe/accounts.json with "manager": the id of the account the
manager's own runs use.

With no file there is exactly one account, the default: Claude in ~/.claude, which sets nothing, so the
app behaves exactly as it did before accounts existed."""
import json
import os
import re
from pathlib import Path

HOME = str(Path.home())
DEFAULT = {"id": "default", "name": "Default", "engine": "claude", "home": "~/.claude"}
FOLDERS = Path(HOME) / ".claude-accounts"      # where a new account's settings folder is made


def tilde(path):
    path = str(path)
    for home in (HOME, os.path.realpath(HOME)):
        if path == home or path.startswith(home + "/"):
            return "~" + path[len(home):]
    return path


def expand(path):
    return os.path.realpath(os.path.expanduser(str(path)))


def load(path):
    """{"accounts": [...], "manager": id}. The default account is always there and always first."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    out, seen = [], set()
    for a in data.get("accounts") or []:
        if not isinstance(a, dict):
            continue
        aid = re.sub(r"[^\w-]", "", str(a.get("id") or ""))[:40]
        if not aid or aid in seen:
            continue
        seen.add(aid)
        out.append({"id": aid, "name": str(a.get("name") or aid)[:60], "engine": str(a.get("engine") or "claude")[:30],
                    "home": str(a.get("home") or (DEFAULT["home"] if aid == "default" else ""))})
    if "default" not in seen:
        out.insert(0, dict(DEFAULT))
    else:
        out.sort(key=lambda a: a["id"] != "default")
        out[0]["home"], out[0]["engine"] = DEFAULT["home"], DEFAULT["engine"]      # the default is always Claude in ~/.claude
    out = [a for a in out if a["home"]]
    manager = str(data.get("manager") or "default")
    if manager not in {a["id"] for a in out}:
        manager = "default"
    return {"accounts": out, "manager": manager}


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"accounts": [dict(a, home=tilde(expand(a["home"])) if a["id"] != "default" else DEFAULT["home"])
                                            for a in data["accounts"]], "manager": data["manager"]}, indent=2) + "\n")
    os.replace(tmp, path)


def slug(name, taken):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32] or "account"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out
