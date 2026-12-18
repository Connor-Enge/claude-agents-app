"""The Claude Code engine: how the app finds, starts and reads Claude Code agents.

Everything here was in dashboard.py and launcher/vibe before engines existed, and behaves the same.
One account is one Claude settings folder (CLAUDE_CONFIG_DIR): its own sign-in, sessions/, projects/
(the transcripts), settings and memory. The default account is ~/.claude and sets nothing, exactly as
before; Claude Code treats an explicit CLAUDE_CONFIG_DIR=~/.claude differently from none at all (it then
looks for .claude.json inside that folder), so the default folder is never passed as a variable.
"""
import glob
import base64
import json
import os
import re
import shlex
import subprocess
import time
import urllib.parse
from pathlib import Path

from .common import HOME, close_turn, link_kind, link_label, LINK, NAMED, see, SEEN_EXT, stamp, model_name, reset, \
    EVENTS_PER_TURN

NAME = "claude"
LABEL = "Claude"
# questions: live multiple-choice questions read off its screen · aside: side questions (/btw) · slash: / commands
# remote: Remote Control (the phone side) · cost: cost per session (from its status line) · manager: can run the manager's reads
FEATURES = {"questions", "aside", "slash", "remote", "cost", "manager"}
host = None     # the launcher module (tmux, ps, Ghostty helpers), set by engines.bind()
DEFAULT_HOME = os.path.join(HOME, ".claude")
COPY = ("settings.json", "CLAUDE.md")      # what "Same settings as …" copies into a new account's folder
BIN = os.path.join(HOME, ".local/bin/claude")     # where Claude Code's installer puts it, else wherever it is on the PATH
if not os.path.exists(BIN):
    import shutil
    BIN = shutil.which("claude") or shutil.which("claude", path="/opt/homebrew/bin:/usr/local/bin") or BIN


def _home(account):
    return os.path.realpath(os.path.expanduser(account.get("home") or DEFAULT_HOME))


def is_default(account):
    return _home(account) == os.path.realpath(DEFAULT_HOME)


def env(account):
    """The environment variables that run `claude` under this account ({} for the default one)."""
    return {} if is_default(account) else {"CLAUDE_CONFIG_DIR": _home(account)}


def start_command(account, label, cwd, prompt_file=None, resume=None, fork=False, extra="", code=False):
    """The shell command that starts (or reopens) a Claude Code agent under this account. code: in Code Mode
    (experimental: the agent writes short scripts that run several steps at once). It can only be chosen at start."""
    pre = "".join(f"{k}={shlex.quote(v)} " for k, v in env(account).items())
    pre += "CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1 " if code else ""
    if resume and fork:
        cmd = f"claude --resume {shlex.quote(resume)} --fork-session -n {shlex.quote(label)}"
    elif resume:
        cmd = f"claude --resume {shlex.quote(resume)}"
    else:
        cmd = f"claude -n {shlex.quote(label)}"
    if extra.strip():
        cmd += " " + extra.strip()
    if prompt_file:
        cmd += f' "$(cat {shlex.quote(str(prompt_file))})"'
    return pre + cmd


def prompt_box(lines):
    """What is in Claude Code's prompt box (the text after ❯ above a ─ line), or None if none is on screen."""
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("❯") and i + 1 < len(lines) and lines[i + 1].startswith("─"):
            return lines[i][1:].strip()
    return None


def rules_option(path):
    """How a file of working rules is added to a new agent's instructions."""
    return f"--append-system-prompt-file {shlex.quote(str(path))}"


def worktree_option(slug):
    """How an agent is given its own isolated copy of a git repo (two agents in one repo overwrite each other)."""
    return f"-w {shlex.quote(slug)}"


def sessions(account):
    """Every live Claude Code session of this account, as the launcher's agent dicts."""
    return host.agents(None if is_default(account) else _home(account))


def transcript_path(account, sid):
    if not sid:
        return None
    return next(iter(Path(_home(account), "projects").glob(f"*/{sid}.jsonl")), None)


def signed_in(account):
    """{"in": bool, "who": email, "plan": what Claude reports} from `claude auth status`, or None if it can't tell."""
    try:
        p = subprocess.run([BIN, "auth", "status"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                           env=dict(host.clean_env(), PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", **env(account)))
        d = json.loads(p.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return {"in": bool(d.get("loggedIn")), "who": str(d.get("email") or ""), "plan": str(d.get("subscriptionType") or "")}


# ---------------------------------------------------------------- reading a conversation
# What a step was, in words a non-programmer reads: (group shown in a turn's summary, what it is doing now).
def describe(name, inp):
    inp = inp if isinstance(inp, dict) else {}
    base = lambda k: os.path.basename(str(inp.get(k) or "")) or "a file"
    if name == "Bash":
        return "commands", str(inp.get("description") or "Running a command").strip()
    if name == "Read":
        return "files read", "Reading " + base("file_path")
    if name in ("Grep", "Glob"):
        return "searches", "Searching the project"
    if name in ("Edit", "MultiEdit"):
        return "edits", "Editing " + base("file_path")
    if name == "Write":
        return "edits", "Writing " + base("file_path")
    if name in ("Agent", "Task"):
        return "helpers briefed", "Briefing a helper: " + str(inp.get("description") or "a task")
    if name == "Workflow":
        return "helpers briefed", "Running a team of helpers"
    if name == "SendMessage":
        return "helper messages", "Messaging a helper"
    if name == "WebSearch":
        return "web lookups", "Searching the web: " + str(inp.get("query") or "")[:80]
    if name == "WebFetch":
        return "web lookups", "Reading " + (urllib.parse.urlsplit(str(inp.get("url") or "")).netloc or "a web page")
    if name == "Artifact":
        return "pages published", "Publishing a page"
    if name == "Skill":
        return "skills", f"Running the {inp.get('skill') or ''} skill".replace("  ", " ")
    if name == "AskUserQuestion":
        return "questions", "Asking you a question"
    if name.startswith("mcp__"):
        parts = name.split("__")
        server = parts[1].replace("claude_ai_", "").replace("_", " ").strip() if len(parts) > 1 else "a service"
        verb = parts[2].replace("_", " ") if len(parts) > 2 else ""
        return f"{server} calls", f"Using {server}: {verb}".strip(": ")
    if name in ("ScheduleWakeup", "CronCreate", "Monitor"):
        return "timers", "Setting a timer"
    if name == "ToolSearch":
        return "other steps", "Loading tools"
    return "other steps", name



def given(name, inp):
    """What a step was given, to show under it: the command it ran, the file it touched, what it searched for."""
    inp = inp if isinstance(inp, dict) else {}
    short = lambda k: str(inp.get(k) or "").replace(HOME, "~")
    if name == "Bash":
        return short("command")
    if name in ("Read", "Edit", "MultiEdit", "Write", "NotebookEdit"):
        return short("file_path") or short("notebook_path")
    if name == "Grep":
        return f'"{inp.get("pattern") or ""}" in {short("path") or "the project"}'
    if name == "Glob":
        return short("pattern")
    if name in ("Agent", "Task"):
        return str(inp.get("prompt") or "")
    if name == "WebFetch":
        return str(inp.get("url") or "")
    if name == "WebSearch":
        return str(inp.get("query") or "")
    if name == "Skill":
        return (str(inp.get("skill") or "") + " " + str(inp.get("args") or "")).strip()
    if name == "AskUserQuestion":
        return " / ".join(str(q.get("question") or "") for q in (inp.get("questions") or []) if isinstance(q, dict))
    try:
        return json.dumps(inp, ensure_ascii=False) if inp else ""
    except (TypeError, ValueError):
        return ""



def clean_prompt(text):
    """What the person actually typed, without the wrappers Claude Code adds around it."""
    text = re.sub(r"<(system-reminder|ide_opened_file|ide_selection|ide_diagnostics)>.*?</\1>", "", text, flags=re.S)
    if "<local-command-stdout>" in text or "<local-command-caveat>" in text or text.lstrip().startswith(
            ("<task-notification>", "Caveat: The messages below")):
        return ""
    m = re.search(r"<command-name>(/[\w:.-]+)</command-name>", text)
    if m:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        return (m.group(1) + " " + (args.group(1).strip() if args else "")).strip()
    text = re.sub(r"<pasted_content[^>]*>(.*?)</pasted_content>",
                  lambda p: "\n[pasted]\n" + p.group(1).strip()[:1500] + ("…" if len(p.group(1)) > 1500 else "") + "\n", text, flags=re.S)
    text = re.sub(r"</?pasted_content[^>]*>", "", text)       # one left open (its end was cut off): the tag itself is never his words
    return text.strip()



def result(st, raw):
    """What a step gave back, attached to that step in the reply being built (a short excerpt: results
    can be whole files or pictures)."""
    cur = st["cur"]
    waiting = cur.get("open") if cur else None
    if not waiting:
        return
    if len(raw) > 400_000:      # too big to be worth reading in full: just mark whose it was
        m = re.search(rb'"tool_use_id":"([^"]+)"', raw[:6000])
        ev = waiting.pop(m.group(1).decode(), None) if m else None
        if ev:
            ev["out"], ev["more"] = "(a long result, not shown here)", True
        return
    try:
        e = json.loads(raw)
        content = e["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return
    if e.get("isSidechain") or not isinstance(content, list):
        return
    at = stamp(e.get("timestamp") or "")
    for b in content:
        if not isinstance(b, dict) or b.get("type") != "tool_result":
            continue
        ev = waiting.pop(b.get("tool_use_id"), None)
        if (st.get("ask") or {}).get("id") == b.get("tool_use_id"):
            st["ask"] = None            # answered (or cancelled)
        if not ev:
            continue
        c = b.get("content")
        parts = c if isinstance(c, list) else []
        text = c if isinstance(c, str) else "\n".join(str(x.get("text") or "") for x in parts if isinstance(x, dict) and x.get("type") == "text")
        text = text.strip()
        ev["out"] = text[:1500]
        if len(text) > 1500:
            ev["more"] = True
        pics = sum(1 for x in parts if isinstance(x, dict) and x.get("type") == "image")
        if pics:
            ev["pics"] = pics
        if b.get("is_error"):
            ev["err"] = True
        if at and ev.get("at"):
            ev["took"] = max(0, at - ev["at"])


def note(st, raw):
    try:
        e = json.loads(raw)
        content = e["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return
    kind = e.get("type")
    if kind not in ("assistant", "user") or e.get("isSidechain"):
        return
    at = stamp(e.get("timestamp") or "")

    if kind == "user":
        if e.get("turnOrigin"):
            st["origin"] = str(e["turnOrigin"])
        if e.get("isCompactSummary"):
            close_turn(st)
            st["seq"] += 1
            st["turns"].append({"id": st["seq"], "role": "note", "at": at,
                                "text": "The earlier conversation was summarised here to free up the agent's memory."})
            return
        if e.get("isMeta"):
            return
        texts, images = [], 0
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    return
                if b.get("type") == "image":
                    images += 1
                elif b.get("type") == "text":
                    texts.append(b.get("text") or "")
        text = "\n".join(t for t in (clean_prompt(t) for t in texts) if t).strip()
        if text.startswith("[Request interrupted by user"):
            st["now"], st["ask"] = "", None
            if st["cur"]:
                st["cur"]["stopped"] = True
            elif st["turns"] and st["turns"][-1]["role"] == "agent":
                st["turns"][-1]["stopped"] = True
            return
        if not text and not images:
            return
        close_turn(st)
        st["seq"] += 1
        st["turns"].append({"id": st["seq"], "role": "you", "text": text[:12000], "at": at, "images": images}
                           | ({"u": str(e.get("uuid") or "")} if images and e.get("uuid") else {}))
        st["asked"], st["asked_at"] = text[:600], at
        st["now"], st["ask"] = "", None
        st["prompts"] += 1
        return

    if not isinstance(content, list):
        return
    msg = e["message"]
    usage = msg.get("usage") or {}
    if usage:
        st["ctx"] = (usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0) + \
                    (usage.get("cache_creation_input_tokens") or 0)
        st["out"] += usage.get("output_tokens") or 0
    if msg.get("model") and not str(msg["model"]).startswith("<"):
        st["model"] = msg["model"]
    if e.get("effort"):
        st["effort"] = str(e["effort"])
    cur = st["cur"]
    if cur is None:
        st["seq"] += 1
        cur = st["cur"] = {"id": st["seq"], "role": "agent", "text": "", "notes": [], "tools": {}, "steps": 0,
                           "at": at, "end": at, "stopped": False, "events": [], "open": {}}
    events = cur.setdefault("events", [])
    cur["end"] = at or cur["end"]
    if at:
        minute = int(at // 60)
        st["pulse"][minute] = st["pulse"].get(minute, 0) + 1
        if len(st["pulse"]) > 2200:
            floor = minute - 1500
            st["pulse"] = {m: n for m, n in st["pulse"].items() if m >= floor}
    for b in content:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "thinking":
            ms = e.get("thinkingDurationMs") or 0
            if events and events[-1]["k"] == "think":      # several in a row are one pause
                events[-1]["ms"] += ms
            elif ms >= 1000:
                events.append({"k": "think", "ms": ms, "at": at})
        if b.get("type") == "text" and (b.get("text") or "").strip():
            text = b["text"].strip()
            events.append({"k": "say", "text": text[:6000], "at": at})
            if cur["text"]:
                cur["notes"].append(cur["text"][:400])
                del cur["notes"][:-10]
            cur["text"] = text[:16000]
            st["said"] = text
            st["now"], st["now_at"] = "", at
            for m in NAMED.finditer(text):
                see(st, m.group(1), e.get("cwd") or "")
            for m in LINK.finditer(text):
                url = m.group(2) or m.group(3)
                if len(url) > 600:
                    continue
                try:
                    kind = link_kind(url)
                except ValueError:                  # not an address after all, e.g. "http://[::1" cut short
                    continue
                old = st["links"].pop(url, None)
                st["links"][url] = {"url": url, "kind": kind, "at": at, "first": (old or {}).get("first") or at,
                                    "label": (m.group(1) or (old or {}).get("label") or link_label(url)).strip("*` ")}
                while len(st["links"]) > 80:
                    st["links"].popitem(last=False)
        elif b.get("type") == "tool_use":
            name, inp = b.get("name") or "", b.get("input") or {}
            group, doing = describe(name, inp)
            if name == "AskUserQuestion" and isinstance(inp, dict) and isinstance(inp.get("questions"), list):
                st["ask"] = {"id": b.get("id") or "", "questions": [
                    {"question": str(q.get("question") or ""), "header": str(q.get("header") or ""), "multi": bool(q.get("multiSelect")),
                     "options": [{"label": str(o.get("label") or ""), "about": str(o.get("description") or "")}
                                 for o in (q.get("options") or []) if isinstance(o, dict)][:9]}
                    for q in inp["questions"] if isinstance(q, dict)][:6]}
            ev = {"k": "tool", "name": name, "group": group, "what": doing[:200], "cmd": given(name, inp)[:700], "at": at}
            if name in ("Edit", "MultiEdit", "Write") and isinstance(inp, dict) and inp.get("file_path"):
                ev["path"] = str(inp["file_path"])
            if name == "AskUserQuestion" and st.get("ask"):
                ev["qs"] = st["ask"]["questions"]
            if name in ("Agent", "Task", "Workflow"):
                ev["id"] = str(b.get("id") or "")
                ev["desc"] = str(inp.get("description") or inp.get("name") or "")[:160] if isinstance(inp, dict) else ""
                ev["kind"] = str(inp.get("subagent_type") or "") if isinstance(inp, dict) else ""
                ev["bg"] = bool(isinstance(inp, dict) and inp.get("run_in_background"))
            events.append(ev)
            if b.get("id"):
                cur.setdefault("open", {})[b["id"]] = ev
            if len(events) > EVENTS_PER_TURN:
                del events[:len(events) - EVENTS_PER_TURN]
                cur["cut"] = True
            cur["tools"][group] = cur["tools"].get(group, 0) + 1
            cur["steps"] += 1
            st["steps"] += 1
            st["now"], st["now_at"] = doing[:160], at
            if name in ("Agent", "Task"):
                st["helpers"] += 1
            if name == "Read" and isinstance(inp, dict) and str(inp.get("file_path") or "").lower().endswith(SEEN_EXT[:6]):
                see(st, str(inp["file_path"]))
            if name in ("Edit", "Write", "MultiEdit"):
                fp = inp.get("file_path") if isinstance(inp, dict) else None
                if fp:
                    if fp in st["files"]:
                        st["files"].remove(fp)
                    st["files"].append(fp)      # most recent last


NOTICE = re.compile(r"<summary>(.*?)</summary>", re.S)


def queued(st, raw):
    """Something that reached the agent while it was working: a message he typed mid-run, or word that
    a background job or helper finished. Both go into the reply being built, where they happened."""
    try:
        e = json.loads(raw)
    except ValueError:
        return
    a = e.get("attachment") or {}
    if e.get("isSidechain") or a.get("type") != "queued_command":
        return
    cur = st["cur"]
    if not cur:
        return
    prompt = a.get("prompt")
    pics = sum(1 for x in prompt if isinstance(x, dict) and x.get("type") == "image") if isinstance(prompt, list) else 0
    if isinstance(prompt, list):
        prompt = "\n".join(str(x.get("text") or "") for x in prompt if isinstance(x, dict) and x.get("type") == "text")
    prompt = str(prompt or "")
    at = stamp(e.get("timestamp") or a.get("timestamp") or "")
    events = cur.setdefault("events", [])
    if prompt.lstrip().startswith("<task-notification>"):
        m = NOTICE.search(prompt)
        if m:
            events.append({"k": "done", "text": m.group(1).strip()[:300], "fail": "<status>failed</status>" in prompt, "at": at})
        return
    text = clean_prompt(prompt)
    if text or pics:
        events.append({"k": "you", "text": text[:6000], "at": at} | ({"images": pics, "u": str(e["uuid"])} if pics and e.get("uuid") else {}))


def picture(path, uuid, i):
    """The i-th picture he sent with one message (found by the message's id), as (bytes, type), or None.
    Pictures live in the conversation file itself, so the view fetches them from here when it shows them."""
    key = b'"uuid":"' + uuid.encode() + b'"'
    try:
        with open(path, "rb") as f:
            for raw in f:
                if key not in raw:
                    continue
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if e.get("uuid") != uuid:
                    continue
                c = (e.get("message") or {}).get("content")
                if not isinstance(c, list):
                    c = (e.get("attachment") or {}).get("prompt")
                pics = [b for b in c if isinstance(b, dict) and b.get("type") == "image"] if isinstance(c, list) else []
                if i >= len(pics):
                    return None
                src = pics[i].get("source") or {}
                if src.get("type") != "base64":
                    return None
                kind = str(src.get("media_type") or "image/png")
                if kind not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
                    return None
                return base64.b64decode(src.get("data") or ""), kind
    except (OSError, ValueError):
        return None
    return None


def read(path, st):
    """Fold what has been appended to a transcript since last time into the session's state.
    Transcripts hold huge entries (screenshots, request copies), so "the last few megabytes" can
    miss things; reading forward once does not."""
    try:
        size = os.path.getsize(path) if path else 0
        if size < st["offset"]:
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
                    if raw.startswith(b'{"type":"a'):       # request copies and titles
                        if raw.startswith(b'{"type":"ai-title"'):
                            try:
                                st["title"] = json.loads(raw).get("aiTitle") or st["title"]
                            except ValueError:
                                pass
                        continue
                    if b'"attachment":{"type":"queued_command"' in raw[:600]:
                        try:
                            queued(st, raw)
                        except Exception as e:
                            print(f"scan {path.name}: queued: {e!r}", flush=True)
                        continue
                    if b'"type":"user"' in raw[:3000] and b'"type":"tool_result"' in raw[:8000]:
                        try:
                            result(st, raw)
                        except Exception as e:      # a result is extra detail; never let one stop the reading
                            print(f"scan {path.name}: result: {e!r}", flush=True)
                        continue
                    if b'"type":"assistant"' in raw or b'"type":"user"' in raw:
                        try:
                            note(st, raw)
                        except Exception as e:      # one odd entry must not lose the lines after it
                            print(f"scan {path.name}: {e!r}", flush=True)
    except OSError:
        pass
    return st


# ---------------------------------------------------------------- helpers (subagents)
def helpers(path):
    """The helpers (subagents) an agent started, read from the folder beside its conversation file."""
    if not path:
        return {"running": [], "recent": [], "total": 0, "done": 0}
    base = str(path)[:-6] + "/subagents"
    cache = _team.setdefault(str(path), {})
    now, entries = time.time(), []
    for meta in glob.glob(base + "/**/agent-*.meta.json", recursive=True):
        log = meta[:-10] + ".jsonl"
        try:
            ms, ls = os.stat(meta), os.stat(log)
        except OSError:
            continue
        key = (ms.st_mtime, ls.st_mtime, ls.st_size)
        hit = cache.get(meta)
        if not hit or hit[0] != key:
            try:
                d = json.loads(Path(meta).read_text())
            except (OSError, ValueError):
                d = {}
            entry = {"id": os.path.basename(meta)[6:-10], "what": str(d.get("description") or "A helper")[:140],
                     "type": str(d.get("agentType") or ""), "model": model_name(d.get("pickedEffortModel") or d.get("model")),
                     "finished": bool(d.get("finished")) or bool(d.get("stoppedByUser")), "stopped": bool(d.get("stoppedByUser")),
                     "started": getattr(ls, "st_birthtime", ls.st_ctime), "last": ls.st_mtime, "log": log,
                     "team": "/workflows/" in meta, "tool": str(d.get("toolUseId") or "")}
            hit = cache[meta] = (key, entry)
        entries.append(hit[1])
    running = [e for e in entries if not e["finished"] and now - e["last"] < 600]
    running.sort(key=lambda e: e["started"])
    ids = {e["id"] for e in running}
    done = sorted((e for e in entries if e["id"] not in ids), key=lambda e: -e["last"])
    view = lambda e, doing="": {"id": e["id"], "what": e["what"], "type": e["type"], "model": e["model"], "team": e["team"],
                                "for": max(0, (now if e["id"] in ids else e["last"]) - e["started"]), "quiet": now - e["last"],
                                "stopped": e["stopped"], "doing": doing, "tool": e.get("tool", ""), "started": e["started"],
                                "state": "running" if e["id"] in ids else "stopped" if e["stopped"] else "done"}
    return {"running": [view(e, helper_doing(e["log"])) for e in running[:40]],
            "recent": [view(e) for e in done[:40]], "total": len(entries), "done": len(done)}

def helper_doing(log):
    """The last step a running helper took, from the end of its own transcript."""
    try:
        with open(log, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 200_000))
            lines = f.read().split(b"\n")
    except OSError:
        return ""
    for raw in reversed(lines):
        if b'"tool_use"' not in raw or b'"type":"assistant"' not in raw:
            continue
        try:
            blocks = json.loads(raw)["message"]["content"]
        except (ValueError, KeyError, TypeError):
            continue
        for b in reversed(blocks if isinstance(blocks, list) else []):
            if isinstance(b, dict) and b.get("type") == "tool_use":
                return describe(b.get("name") or "", b.get("input"))[1][:140]
    return ""


# ---------------------------------------------------------------- past conversations
_team = {}      # conversation file -> {meta path: (stamp, entry)}
_past = {}      # conversation file -> ((mtime, size), entry or None)


def history(account):
    """Every past conversation of this account, as entries for the History tab (only changed files are read again)."""
    out = []
    for path in Path(_home(account), "projects").glob("*/*.jsonl"):
        try:
            s = path.stat()
        except OSError:
            continue
        key, hit = (s.st_mtime, s.st_size), _past.get(path)
        if not hit or hit[0] != key:
            hit = _past[path] = (key, read_past(path, s))
        if hit[1]:
            out.append(dict(hit[1]))
    return out


def read_past(path, s):
    """One past conversation: where it ran, what it was about, how it ended. None for automated runs."""
    entry = {"sid": path.name[:-6], "title": "", "cwd": "", "first": "", "last_prompt": "", "cost": None,
             "last": s.st_mtime, "size": s.st_size, "via": ""}
    try:
        with open(path, "rb") as f:
            head = f.read(300_000)
            f.seek(max(0, s.st_size - 700_000))
            tail = f.read() if s.st_size > 300_000 else head
    except OSError:
        return None
    for raw in head.split(b"\n")[:-1]:
        if raw.startswith(b'{"type":"api-request') or len(raw) > 60_000:
            continue
        if not entry["via"] or not entry["first"]:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if e.get("entrypoint") and not entry["via"]:
                entry["via"], entry["cwd"] = e["entrypoint"], e.get("cwd") or ""
                if entry["via"].startswith("sdk"):
                    return None
            if e.get("type") == "user" and not e.get("isMeta") and not e.get("isSidechain") and not entry["first"]:
                c = (e.get("message") or {}).get("content")
                text = c if isinstance(c, str) else "\n".join(b.get("text") or "" for b in c if isinstance(b, dict)
                                                                and b.get("type") == "text") if isinstance(c, list) else ""
                entry["first"] = clean_prompt(text)[:400]
        else:
            break
    if not entry["via"]:
        return None
    for raw in tail.split(b"\n"):
        if not raw.startswith((b'{"type":"ai-title"', b'{"type":"last-prompt"', b'{"type":"cost-state"', b'{"type":"custom-title"')):
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e["type"] == "ai-title":
            entry["title"] = e.get("aiTitle") or entry["title"]
        elif e["type"] == "custom-title":            # the name it was started under (-n) or given with /rename
            entry["name"] = str(e.get("customTitle") or "")[:120] or entry.get("name", "")
        elif e["type"] == "last-prompt":
            entry["last_prompt"] = clean_prompt(str(e.get("lastPrompt") or ""))[:400]
        elif e.get("totalCostUSD"):
            entry["cost"] = max(entry["cost"] or 0, e["totalCostUSD"])
    if not (entry["title"] or entry["first"] or entry["last_prompt"]):
        return None
    entry["place"] = host.place(entry["cwd"]) if entry["cwd"] else ""
    entry["hay"] = " ".join((entry.get("name", ""), entry["title"], entry["first"], entry["last_prompt"], entry["place"])).lower()
    return entry
