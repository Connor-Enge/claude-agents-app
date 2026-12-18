"""The Codex engine: how the app finds, starts and reads OpenAI Codex CLI agents (checked against Codex 0.167.2).

One account is one Codex settings folder (CODEX_HOME): its own sign-in, config.toml, sessions/ (the
conversations) and its own background server. The default account is ~/.codex and sets nothing.

How Codex keeps a session, as this adapter reads it:
  sessions/YYYY/MM/DD/rollout-<start time>-<thread id>.jsonl
      One conversation ("thread"), one JSON object per line, appended as it goes: session_meta first (id, cwd,
      originator, source: "cli" for a person at the terminal, "exec" for a scripted run), then per turn
      event_msg task_started ... task_complete (or turn_aborted), the person's and the agent's messages as
      event_msg item_completed (UserMessage, AgentMessage, CommandExecution, FileChange, McpToolCall, WebSearch),
      the model's own items as response_item (function_call, function_call_output, web_search_call, message),
      turn_context (cwd, model, effort) and event_msg token_count. The file only appears with the first message.
  thread-writer-locks/<thread id>.lock
      Held (flock) by the process that writes that conversation while it is open. With --no-daemon (how this app
      starts Codex) that is the Codex terminal program itself, so a running Codex process is paired with its
      conversation exactly. Without it (Codex started by hand, sharing one background server per folder) the
      server holds every lock, and processes are paired to conversations by folder and start time.
  state_5.sqlite, table threads
      Codex's own short name for each conversation (read only, for titles; missing columns are fine).
"""
import configparser
import ctypes
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from .common import HOME, LINK, NAMED, close_turn, link_kind, link_label, see, stamp, EVENTS_PER_TURN

NAME = "codex"
LABEL = "Codex"
# Not supported for Codex agents in this app: live multiple-choice questions read off the screen (questions),
# side questions (aside), Claude's / commands and its model and memory menus (slash), Remote Control (remote),
# cost per session (cost: Codex reports tokens, not dollars), and running the manager's own reads (manager).
FEATURES = set()
host = None     # the launcher module, set by engines.bind()
DEFAULT_HOME = os.path.join(HOME, ".codex")
COPY = ("config.toml", "AGENTS.md")        # what "Same settings as …" copies: its settings (model, provider) and instructions
BIN = shutil.which("codex") or shutil.which("codex", path="/opt/homebrew/bin:/usr/local/bin") or "codex"
TITLE_VAR = "VIBE_AGENT_TITLE"      # the name the app gave an agent, carried in its environment (Codex has no name option)
# Run without the shared background server, so the Codex process itself holds its conversation (see above), and
# skip the "update available" screen, which would otherwise stand between a new agent and its first instruction.
BASE = "--no-daemon -c check_for_update_on_startup=false"
# Codex's commands that are not a conversation (a process running one of these is not an agent).
NOT_SESSIONS = {"exec", "e", "review", "login", "logout", "mcp", "mcp-server", "plugin", "app-server", "remote-control", "app",
                "completion", "update", "doctor", "sandbox", "debug", "apply", "a", "queue", "archive", "delete", "unarchive",
                "migrate-rollouts", "migrate-nfs-db", "cloud", "exec-server", "features", "help", "agents", "responses-api-proxy",
                "stdio-to-uds", "generate-ts", "--version", "-V", "--help", "-h"}


def _home(account):
    return os.path.realpath(os.path.expanduser(account.get("home") or DEFAULT_HOME))


def is_default(account):
    return _home(account) == os.path.realpath(DEFAULT_HOME)


def env(account):
    """The environment variables that run `codex` under this account ({} for the default one)."""
    return {} if is_default(account) else {"CODEX_HOME": _home(account)}


# ---------------------------------------------------------------- starting
def start_command(account, label, cwd, prompt_file=None, resume=None, fork=False, extra="", code=False):     # code: Claude only, ignored here
    """The shell command that starts (or reopens) a Codex agent under this account."""
    pre = "".join(f"{k}={shlex.quote(v)} " for k, v in env(account).items()) + f"{TITLE_VAR}={shlex.quote(label)} "
    if resume:
        cmd = f"codex {'fork' if fork else 'resume'} {BASE}"
    else:
        cmd = f"codex {BASE}"
    if extra.strip():
        cmd += " " + extra.strip()
    if resume:
        cmd += " " + shlex.quote(resume)
    if prompt_file:
        cmd += f' "$(cat {shlex.quote(str(prompt_file))})"'
    return pre + cmd


def rules_option(path):
    """Codex adds `developer_instructions` to every turn's instructions without replacing its own; the file's text
    goes in as that setting (a value that isn't TOML is taken as plain text)."""
    return f'-c developer_instructions="$(cat {shlex.quote(str(path))})"'


def worktree_option(slug):
    """Codex makes its own isolated git copy with --worktree (it picks the name itself)."""
    return "--worktree"


# ---------------------------------------------------------------- is it at its input box
def prompt_box(lines):
    """What is in Codex's input box (the `›` line near the foot of its screen and any wrapped lines under it),
    or None when the foot of the screen is not its input box (a numbered choice, a sign-in screen)."""
    for i in range(len(lines) - 1, max(-1, len(lines) - 14), -1):
        if lines[i].startswith("› "):
            if re.match(r"› \d+\. ", lines[i]):
                return None                 # "› 1. Yes, proceed": a choice it is showing, not its input box
            box = [lines[i][2:].rstrip()]
            for more in lines[i + 1:]:
                if not more.startswith("  ") or not more.strip():
                    break
                box.append(more.strip())
            return "\n".join(box).strip()
    return None


def choice_on_screen(lines):
    """A numbered choice Codex is showing (asking to run a command, to trust a folder, to update, to sign in)."""
    return any(re.match(r"\s*› \d+\. ", l) for l in lines[-25:])


# ---------------------------------------------------------------- the processes
_procs = (0.0, [])          # (when, [{pid, start, cmd}]) every Codex conversation process on this Mac
_envs = {}                  # pid -> (CODEX_HOME or "", title or "")
_pairs = {}                 # home -> (key, {pid: thread id})
_status = {}                # rollout path -> {"offset", "open", "at", "cwd"}


def _codex_processes():
    """Every running Codex conversation (the interactive program, not its servers or scripted runs)."""
    global _procs
    if time.time() - _procs[0] < 1.0:
        return _procs[1]
    out, now = [], time.time()
    for line in host.run(["ps", "-axo", "pid=,etime=,command="]).splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        words = parts[2].split()
        if os.path.basename(words[0]) != "codex" or (len(words) > 1 and words[1] in NOT_SESSIONS):
            continue
        out.append({"pid": int(parts[0]), "start": now - _etime(parts[1]), "cmd": parts[2]})
    _procs = (now, out)
    for pid in set(_envs) - {p["pid"] for p in out}:
        _envs.pop(pid, None)
    return out


def _etime(text):
    """Seconds from ps's elapsed time ([[dd-]hh:]mm:ss)."""
    days, _, rest = text.rpartition("-")
    nums = [int(x) for x in rest.split(":") if x.isdigit()]
    secs = 0
    for n in nums:
        secs = secs * 60 + n
    return secs + (int(days) * 86400 if days.isdigit() else 0)


def _environ(pid):
    """A process's environment variables ({} if it can't be read): /proc on Linux, the kernel's copy on macOS."""
    if os.path.exists(f"/proc/{pid}/environ"):
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            return {}
        return dict(x.decode("utf-8", "replace").split("=", 1) for x in raw if b"=" in x)
    if sys.platform != "darwin":
        return {}
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        size = ctypes.c_size_t(0)
        mib = (ctypes.c_int * 3)(1, 49, pid)            # CTL_KERN, KERN_PROCARGS2
        if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
            return {}
    except (OSError, AttributeError):
        return {}
    data = buf.raw[:size.value]
    argc = int.from_bytes(data[:4], sys.byteorder)
    rest = data[4:].split(b"\0")
    items = [x for x in rest if x]          # executable path, then argv, then the environment
    return dict(x.decode("utf-8", "replace").split("=", 1) for x in items[1 + argc:] if b"=" in x)


def _who(pid):
    if pid not in _envs:
        e = _environ(pid)
        _envs[pid] = (e.get("CODEX_HOME", ""), e.get(TITLE_VAR, ""))
    return _envs[pid]


def _lsof(args):
    """lsof's -F output as [(pid, path)] (lsof says "not open" for some files and exits 1: that's fine)."""
    try:
        p = subprocess.run(["lsof", "-w", "-Fpn"] + args, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    out, pid = [], 0
    for line in p.stdout.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid:
            out.append((pid, line[1:]))
    return out


def _cwds(pids):
    if not pids:
        return {}
    if os.path.isdir("/proc"):
        out = {}
        for pid in pids:
            try:
                out[pid] = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                pass
        return out
    return dict(_lsof(["-a", "-d", "cwd", "-p", ",".join(str(p) for p in pids)]))


def pair(home, procs):
    """{pid: thread id} for this folder's running Codex processes. A process that holds a conversation's
    lock is its writer (always so for agents this app starts). Locks held by the shared background server
    are given to the remaining processes: same folder first, then the one started nearest before the lock."""
    locks_dir = os.path.join(home, "thread-writer-locks")
    try:
        key = (os.stat(locks_dir).st_mtime, tuple(sorted(p["pid"] for p in procs)))
    except OSError:
        return {}
    old = _pairs.get(home)
    if old and old[0] == key:
        return old[1]
    locks = {}
    for f in glob.glob(os.path.join(locks_dir, "*.lock")):
        sid = os.path.basename(f)[:-5]
        if not sid.startswith("."):
            locks[f] = sid
    holders = _lsof(["--"] + list(locks)) if locks else []
    mine = {p["pid"] for p in procs}
    out, served = {}, []
    for pid, path in holders:
        sid = locks.get(path) or locks.get(os.path.realpath(path))
        if not sid:
            continue
        if pid in mine:
            out[pid] = sid
        else:
            served.append(sid)
    left = [p for p in procs if p["pid"] not in out]
    if left and served:
        cwds = _cwds([p["pid"] for p in left])
        born = {}
        for sid in served:
            try:
                born[sid] = os.stat(os.path.join(locks_dir, sid + ".lock")).st_mtime
            except OSError:
                born[sid] = 0
        for p in sorted(left, key=lambda p: -p["start"]):         # the latest-started process picks first
            fits = [s for s in served if s not in out.values() and born[s] >= p["start"] - 3]
            same = [s for s in fits if _thread_cwd(home, s) == cwds.get(p["pid"])]
            pick = max(same or fits, key=lambda s: born[s], default=None)
            if pick:
                out[p["pid"]] = pick
    _pairs[home] = (key, out)
    return out


def _thread_cwd(home, sid):
    path = transcript_path({"home": home}, sid)
    if not path:
        return None
    return _turn_status(path)["cwd"]


def _turn_status(path):
    """Is a turn in progress in this conversation, and since when: read forward from where it was left."""
    s = _status.setdefault(str(path), {"offset": 0, "open": False, "at": 0.0, "cwd": None})
    try:
        size = os.path.getsize(path)
        if size < s["offset"]:
            s.update(offset=0, open=False, at=0.0)
        if size == s["offset"]:
            return s
        with open(path, "rb") as f:
            f.seek(s["offset"])
            data = f.read()
    except OSError:
        return s
    end = data.rfind(b"\n") + 1
    s["offset"] += end
    for raw in data[:end].split(b"\n"):
        if b'"type":"task_' in raw or b'"type":"turn_aborted"' in raw or (s["cwd"] is None and b'"type":"session_meta"' in raw[:120]):
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            p = e.get("payload") or {}
            if e.get("type") == "session_meta":
                s["cwd"] = p.get("cwd")
                continue
            kind = p.get("type")
            if kind == "task_started":
                s["open"] = True
            elif kind in ("task_complete", "turn_aborted"):
                s["open"] = False
            else:
                continue
            s["at"] = stamp(e.get("timestamp") or "") or s["at"]
    return s


def sessions(account):
    """Every live Codex session of this account, as the app's agent dicts."""
    home = _home(account)
    procs = [p for p in _codex_processes() if os.path.realpath(_who(p["pid"])[0] or DEFAULT_HOME) == home]
    if not procs:
        return []
    sids = pair(home, procs)
    found = host.locate([p["pid"] for p in procs])
    names = thread_names(home)
    cwds = None
    now, out = time.time(), []
    for p in procs:
        pid, sid = p["pid"], sids.get(p["pid"], "")
        dev, term, pane = found.get(pid, ("", None, ""))
        path = transcript_path(account, sid) if sid else None
        st = _turn_status(path) if path else {"open": False, "at": 0.0, "cwd": None}
        cwd = st["cwd"]
        if not cwd:
            cwds = cwds if cwds is not None else _cwds([x["pid"] for x in procs])
            cwd = cwds.get(pid, "")
        group, label = ("working", "working") if st["open"] else ("waiting", "waiting for you")
        if pane:
            lines = host.tmux("capture-pane", "-p", "-t", f"={pane}:").splitlines()
            if choice_on_screen(lines):
                group, label = "waiting", "needs an answer in its terminal"     # not plain idle: the queue holds
            elif not st["open"] and lines and prompt_box(lines) is None and not path:
                group, label = "waiting", "starting"
        if pane:
            where = "this app"
        elif term:
            where = "Ghostty"
        else:
            where = host.app_of(pid)
        title = _who(pid)[1] or names.get(sid) or (re.sub(r"^\W+", "", term[1]) if term else "") or f"Codex {pid}"
        out.append({"pid": pid, "sid": sid, "kind": "interactive", "title": title, "group": group, "label": label,
                    "age": (now - (st["at"] or p["start"])) * 1000, "cwd": cwd or "", "dev": dev, "term": term[0] if term else "",
                    "where": where, "tmux": pane, "bg": False, "bot": False})
    return out


def transcript_path(account, sid):
    if not sid or not re.fullmatch(r"[\w-]+", sid):
        return None
    home = _home(account)
    hits = glob.glob(os.path.join(home, "sessions", "*", "*", "*", f"rollout-*-{sid}.jsonl")) or \
        glob.glob(os.path.join(home, "archived_sessions", "**", f"rollout-*-{sid}.jsonl"), recursive=True)
    return Path(hits[0]) if hits else None


_names = {}     # home -> (key, {thread id: name})


def thread_names(home):
    """Codex's own short names for its conversations, from its database (read only; {} if it can't be read)."""
    db = os.path.join(home, "state_5.sqlite")
    try:
        key = tuple(os.path.getmtime(db + x) if os.path.exists(db + x) else 0 for x in ("", "-wal"))
    except OSError:
        return {}
    old = _names.get(home)
    if old and old[0] == key:
        return old[1]
    got = {}
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(db)}?mode=ro", uri=True, timeout=1)
        try:
            try:
                rows = con.execute("SELECT id, COALESCE(name, ''), title FROM threads").fetchall()
            except sqlite3.Error:
                rows = con.execute("SELECT id, '', title FROM threads").fetchall()
        finally:
            con.close()
        got = {r[0]: (r[1] or r[2] or "").strip()[:120] for r in rows if (r[1] or r[2])}
    except sqlite3.Error:
        got = {}
    _names[home] = (key, got)
    return got


# ---------------------------------------------------------------- sign-in
def signed_in(account):
    """{"in", "who", "plan"}: signed in to OpenAI (codex login status), or, for a folder set to run on AWS Bedrock,
    whether the AWS sign-in Codex uses is still valid. None if it can't tell."""
    e = dict(host.clean_env(), **env(account))
    try:
        p = subprocess.run([BIN, "login", "status"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=e)
    except (OSError, subprocess.SubprocessError):
        return None
    said = (p.stdout + p.stderr).strip()
    if said.startswith("Logged in"):
        return {"in": True, "who": "", "plan": "ChatGPT" if "ChatGPT" in said else "API key"}
    if _provider(account) == "amazon-bedrock":
        return _aws_signin()
    return {"in": False, "who": "", "plan": ""} if "Not logged in" in said else None


def _provider(account):
    try:
        import tomllib
    except ImportError:         # Python before 3.11
        return ""
    try:
        with open(os.path.join(_home(account), "config.toml"), "rb") as f:
            return str(tomllib.load(f).get("model_provider") or "")
    except (OSError, ValueError):
        return ""


def _aws_signin():
    """Codex on Bedrock signs in through the AWS SDK. With an AWS single sign-on profile that works only while the
    SSO sign-in itself is valid (the AWS command line can keep working longer on cached keys), so look at that."""
    cfg = configparser.RawConfigParser()
    cfg.read(os.environ.get("AWS_CONFIG_FILE") or os.path.join(HOME, ".aws", "config"))
    prof = os.environ.get("AWS_PROFILE") or "default"
    sec = "default" if prof == "default" else f"profile {prof}"
    if not cfg.has_section(sec):
        return None
    session = cfg.get(sec, "sso_session", fallback="")
    if not session:
        return {"in": True, "who": "", "plan": "AWS Bedrock"} if cfg.has_option(sec, "credential_process") else None
    cache = os.path.join(HOME, ".aws", "sso", "cache", hashlib.sha1(session.encode()).hexdigest() + ".json")
    try:
        expires = stamp(json.loads(Path(cache).read_text()).get("expiresAt") or "")
    except (OSError, ValueError):
        expires = 0
    return {"in": expires > time.time(), "who": f"AWS ({session})", "plan": "AWS Bedrock"}


# ---------------------------------------------------------------- reading a conversation
def model_label(mid):
    """openai.gpt-6.2-sol -> GPT-6.2 Sol, gpt-5-codex -> GPT-5 Codex"""
    mid = str(mid or "").split(".", 1)[-1] if str(mid or "").startswith(("openai.", "openai/")) else str(mid or "")
    m = re.match(r"(?i)gpt-([\d.]+)(.*)", mid)
    if not m:
        return mid
    return ("GPT-" + m.group(1) + " " + " ".join(w.capitalize() for w in m.group(2).split("-") if w)).strip()


def describe(name, args):
    """(group shown in a reply's summary, what it is doing now) for one of Codex's steps."""
    args = args if isinstance(args, dict) else {}
    if name in ("exec_command", "shell", "local_shell", "container.exec"):
        cmd = args.get("cmd") or args.get("command") or ""
        cmd = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
        first = cmd.strip().split("\n")[0]
        if first.startswith("apply_patch"):
            return "edits", "Editing files"
        m = re.match(r"(?:cat|nl -ba|head|tail|sed -n \S+)\s+(?:-\S+\s+)*['\"]?([^\s|;'\"]+)", first)
        if m:
            return "files read", "Reading " + os.path.basename(m.group(1))
        if re.match(r"(rg|grep|find|fd|ls)\b", first):
            return "searches", "Searching the project"
        return "commands", "Running a command"
    if name == "write_stdin":
        return "commands", "Waiting on a command"
    if name == "apply_patch":
        return "edits", "Editing files"
    if name == "update_plan":
        return "other steps", "Updating its plan"
    if name == "view_image":
        return "files read", "Looking at a picture"
    if name in ("spawn_agent", "send_input", "wait_agent"):
        return "helpers briefed", "Working with a helper"
    if name == "web_search":
        return "web lookups", "Searching the web"
    if name.startswith("mcp__") or "/" in name:
        parts = name.replace("/", "__").split("__")
        server = parts[1] if len(parts) > 1 else "a service"
        verb = parts[-1].replace("_", " ") if len(parts) > 2 else ""
        return f"{server} calls", f"Using {server}: {verb}".strip(": ")
    return "other steps", name or "A step"


def _args(raw):
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


def _given(name, args, raw):
    cmd = args.get("cmd") or args.get("command")
    if cmd:
        return (" ".join(cmd) if isinstance(cmd, list) else str(cmd)).replace(HOME, "~")
    if isinstance(raw, str) and raw:
        return raw.replace(HOME, "~")
    try:
        return json.dumps(args, ensure_ascii=False) if args else ""
    except (TypeError, ValueError):
        return ""


def _patch_paths(text, cwd):
    out = []
    for m in re.finditer(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", text or "", re.M):
        p = m.group(1).strip()
        out.append(p if p.startswith("/") else os.path.normpath(os.path.join(cwd or "/", p)))
    return out


def _wrote(st, path):
    if path in st["files"]:
        st["files"].remove(path)
    st["files"].append(path)
    del st["files"][:-200]


def _agent(st, at):
    cur = st["cur"]
    if cur is None:
        st["seq"] += 1
        cur = st["cur"] = {"id": st["seq"], "role": "agent", "text": "", "notes": [], "tools": {}, "steps": 0,
                           "at": at, "end": at, "stopped": False, "events": [], "open": {}}
    cur["end"] = at or cur["end"]
    if at:
        minute = int(at // 60)
        st["pulse"][minute] = st["pulse"].get(minute, 0) + 1
        if len(st["pulse"]) > 2200:
            st["pulse"] = {m: n for m, n in st["pulse"].items() if m >= minute - 1500}
    return cur


def _say(st, text, at):
    text = text.strip()
    if not text:
        return
    cur = _agent(st, at)
    cur["events"].append({"k": "say", "text": text[:6000], "at": at})
    if cur["text"]:
        cur["notes"].append(cur["text"][:400])
        del cur["notes"][:-10]
    cur["text"] = text[:16000]
    st["said"] = text
    st["now"], st["now_at"] = "", at
    for m in NAMED.finditer(text):
        see(st, m.group(1), st.get("_cwd") or "")
    for m in LINK.finditer(text):
        url = m.group(2) or m.group(3)
        if len(url) > 600:
            continue
        try:
            kind = link_kind(url)
        except ValueError:
            continue
        old = st["links"].pop(url, None)
        st["links"][url] = {"url": url, "kind": kind, "at": at, "first": (old or {}).get("first") or at, "label": (m.group(1) or (old or {}).get("label") or link_label(url)).strip("*` ")}
        while len(st["links"]) > 80:
            st["links"].popitem(last=False)


def _step(st, name, args, raw, at, call_id=""):
    cur = _agent(st, at)
    group, doing = describe(name, args)
    ev = {"k": "tool", "name": name, "group": group, "what": doing[:200], "cmd": _given(name, args, raw)[:700], "at": at}
    cur["events"].append(ev)
    if call_id:
        cur.setdefault("open", {})[call_id] = ev
    if len(cur["events"]) > EVENTS_PER_TURN:
        del cur["events"][:len(cur["events"]) - EVENTS_PER_TURN]
        cur["cut"] = True
    cur["tools"][group] = cur["tools"].get(group, 0) + 1
    cur["steps"] += 1
    st["steps"] += 1
    st["now"], st["now_at"] = doing[:160], at
    if name in ("spawn_agent",):
        st["helpers"] += 1
    for p in _patch_paths(ev["cmd"] if group == "edits" else "", st.get("_cwd")):
        ev.setdefault("path", p)
        _wrote(st, p)
    return ev


def _result(st, call_id, text, at, err=False, done=True):
    cur = st["cur"]
    waiting = (cur.get("open") or {}) if cur else {}
    ev = waiting.pop(call_id, None) if done else waiting.get(call_id)
    if not ev:
        return
    text = str(text or "").strip()
    ev["out"] = text[:1500]
    if len(text) > 1500:
        ev["more"] = True
    if err:
        ev["err"] = True
    if at and ev.get("at"):
        ev["took"] = max(0, at - ev["at"])


def _you(st, text, at, images=0):
    text = text.strip()
    if not text and not images:
        return
    close_turn(st)
    st["seq"] += 1
    st["turns"].append({"id": st["seq"], "role": "you", "text": text[:12000], "at": at, "images": images})
    st["asked"], st["asked_at"] = text[:600], at
    st["now"] = ""
    st["prompts"] += 1


def note(st, e):
    """Fold one entry of a Codex conversation file into the state."""
    kind, p = e.get("type"), e.get("payload")
    if not isinstance(p, dict):
        return
    at = stamp(e.get("timestamp") or "")
    sub = p.get("type")
    if kind == "session_meta":
        st["_cwd"] = p.get("cwd") or st.get("_cwd") or ""
        return
    if kind == "turn_context":
        st["model"] = str(p.get("model") or st["model"])
        st["effort"] = str(p.get("effort") or st["effort"] or "")
        st["_cwd"] = p.get("cwd") or st.get("_cwd") or ""
        return
    if kind == "event_msg":
        if sub == "item_completed":
            item = p.get("item") or {}
            t = item.get("type")
            texts = [str(c.get("text") or "") for c in (item.get("content") or []) if isinstance(c, dict)]
            if t == "UserMessage":
                st["_items"] = True
                images = sum(1 for c in (item.get("content") or []) if isinstance(c, dict) and "image" in str(c.get("type")).lower())
                _you(st, "\n".join(x for x in texts if x), at, images)
            elif t == "AgentMessage":
                st["_items"] = True
                _say(st, "\n".join(texts), at)
            elif t == "FileChange":
                cur = st["cur"]
                for path in (item.get("changes") or {}):
                    _wrote(st, str(path))
                    if cur:
                        for ev in reversed(cur["events"]):
                            if ev["k"] == "tool" and ev["group"] == "edits":
                                ev.setdefault("path", str(path))
                                break
            elif t == "CommandExecution":
                _result(st, str(item.get("id") or ""), item.get("aggregated_output"), at, err=bool(item.get("exit_code")))
            elif t == "McpToolCall":
                res = item.get("result") or {}
                out = "\n".join(str(c.get("text") or "") for c in (res.get("content") or []) if isinstance(c, dict)) if isinstance(res, dict) else ""
                _result(st, str(item.get("id") or ""), out, at, err=item.get("status") == "failed")
        elif sub in ("user_message", "agent_message") and not st.get("_items"):     # older Codex versions
            if sub == "user_message":
                _you(st, str(p.get("message") or ""), at, len(p.get("images") or []))
            else:
                _say(st, str(p.get("message") or ""), at)
        elif sub == "task_started":
            st["origin"] = "" if ((p.get("turn_attribution") or {}).get("turn_trigger") or "user") == "user" else "scheduled"
            _agent(st, at)
        elif sub == "task_complete":
            err = p.get("error") or {}
            if err and not (st["cur"] and st["cur"]["text"]):
                _say(st, "It stopped with an error: " + str(err.get("message") or "unknown error"), at)
            elif p.get("last_agent_message") and not (st["cur"] and st["cur"]["text"]):
                _say(st, str(p["last_agent_message"]), at)
            st["now"] = ""
        elif sub == "turn_aborted":
            st["now"] = ""
            if st["cur"]:
                st["cur"]["stopped"] = True
            elif st["turns"] and st["turns"][-1]["role"] == "agent":
                st["turns"][-1]["stopped"] = True
        elif sub == "context_compacted":
            close_turn(st)
            st["seq"] += 1
            st["turns"].append({"id": st["seq"], "role": "note", "at": at,
                                "text": "The earlier conversation was summarised here to free up the agent's memory."})
        elif sub == "token_count":
            info = p.get("info") or {}
            last, total = info.get("last_token_usage") or {}, info.get("total_token_usage") or {}
            st["ctx"] = int(last.get("input_tokens") or st["ctx"] or 0)
            st["out"] = int(total.get("output_tokens") or st["out"] or 0)
        return
    if kind == "response_item":
        if sub in ("function_call", "custom_tool_call"):
            name = str(p.get("name") or "")
            if p.get("namespace"):
                name = f"{p['namespace']}__{name}"
            raw = p.get("arguments") if sub == "function_call" else p.get("input")
            _step(st, name, _args(raw) if sub == "function_call" else {}, raw if sub == "custom_tool_call" else "", at, str(p.get("call_id") or ""))
        elif sub in ("function_call_output", "custom_tool_call_output"):
            out = p.get("output")
            if isinstance(out, dict):
                out = out.get("content") or out.get("output") or ""
            if isinstance(out, list):
                out = "\n".join(str(x.get("text") or "") for x in out if isinstance(x, dict))
            cur = st["cur"]
            ev = (cur.get("open") or {}).get(str(p.get("call_id") or "")) if cur else None
            # a command's finished record (item_completed) follows with its exit code: keep it open for that
            _result(st, str(p.get("call_id") or ""), out, at, done=not (ev and ev["name"] in ("exec_command", "shell", "local_shell")))
        elif sub == "web_search_call":
            action = p.get("action") or {}
            q = action.get("query") or action.get("url") or ""
            ev = _step(st, "web_search", {}, str(q), at)
            if action.get("type") == "open_page":
                ev["what"] = "Reading " + (urllib.parse.urlsplit(str(q)).netloc or "a web page")
                st["now"] = ev["what"]
            elif q:
                ev["what"] = ("Searching the web: " + str(q))[:200]
                st["now"] = ev["what"][:160]


def read(path, st):
    """Fold what has been appended to a Codex conversation file since last time into the session's state.
    Codex appends; a file that got shorter was replaced, and is read again from the start."""
    if not path:
        return st
    try:
        size = os.path.getsize(path)
        if size < st["offset"]:
            from .common import reset
            reset(st)
        if size == st["offset"]:
            return st
        with open(path, "rb") as f:
            f.seek(st["offset"])
            carry = b""
            while True:
                chunk = f.read(8_000_000)
                if not chunk:
                    break
                buf = carry + chunk
                end = buf.rfind(b"\n") + 1
                carry = buf[end:]
                st["offset"] += end
                for raw in buf[:end].split(b"\n"):
                    if not raw or b'"type":"reasoning"' in raw[:200] or b'"type":"world_state"' in raw[:120]:
                        continue
                    try:
                        note(st, json.loads(raw))
                    except Exception as e:      # one odd entry must not lose the lines after it
                        print(f"scan {os.path.basename(str(path))}: {e!r}", flush=True)
    except OSError:
        pass
    return st


# ---------------------------------------------------------------- past conversations
_past = {}      # conversation file -> ((mtime, size), entry or None)


def history(account):
    """Every past Codex conversation of this account a person had (scripted `codex exec` runs are left out)."""
    home, out = _home(account), []
    names = thread_names(home)
    for f in glob.glob(os.path.join(home, "sessions", "*", "*", "*", "rollout-*.jsonl")):
        path = Path(f)
        try:
            s = path.stat()
        except OSError:
            continue
        key, hit = (s.st_mtime, s.st_size), _past.get(f)
        if not hit or hit[0] != key:
            hit = _past[f] = (key, read_past(path, s))
        if hit[1]:
            e = dict(hit[1])
            e["title"] = names.get(e["sid"]) or e["title"]
            e["hay"] = " ".join((e["title"], e["hay"])).lower()
            out.append(e)
    return out


def read_past(path, s):
    """One past conversation: where it ran, what it was about. None for scripted runs and empty ones."""
    m = re.search(r"-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", path.name)
    entry = {"sid": m.group(1) if m else path.stem, "title": "", "cwd": "", "first": "", "last_prompt": "", "cost": None,
             "last": s.st_mtime, "size": s.st_size, "via": ""}
    try:
        with open(path, "rb") as f:
            head = f.read(400_000)
            f.seek(max(0, s.st_size - 700_000))
            tail = f.read() if s.st_size > 400_000 else head
    except OSError:
        return None
    prompts = []
    for chunk, first in ((head, True), (tail, False)):
        for raw in chunk.split(b"\n"):
            if raw.startswith(b'{"timestamp"') and b'"type":"session_meta"' in raw[:120] and not entry["via"]:
                try:
                    p = json.loads(raw)["payload"]
                except (ValueError, KeyError):
                    continue
                if p.get("source") == "exec" or "exec" in str(p.get("originator") or "") or p.get("thread_source") == "subagent":
                    return None
                entry["via"], entry["cwd"] = str(p.get("originator") or p.get("source") or "codex"), str(p.get("cwd") or "")
            elif b'"UserMessage"' in raw[:400]:
                try:
                    item = json.loads(raw)["payload"]["item"]
                except (ValueError, KeyError, TypeError):
                    continue
                text = "\n".join(str(c.get("text") or "") for c in (item.get("content") or []) if isinstance(c, dict)).strip()
                if text:
                    prompts.append((first, text))
    if not entry["via"]:
        return None
    heads = [t for f, t in prompts if f]
    entry["first"] = (heads[0] if heads else (prompts[0][1] if prompts else ""))[:400]
    entry["last_prompt"] = (prompts[-1][1] if prompts else "")[:400]
    if not entry["first"]:
        return None
    entry["place"] = host.place(entry["cwd"]) if entry["cwd"] else ""
    entry["hay"] = " ".join((entry["first"], entry["last_prompt"], entry["place"])).lower()
    return entry
