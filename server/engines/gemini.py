"""The Gemini CLI engine: how the app finds, starts and reads Google's Gemini CLI agents.

One account is one Gemini settings folder. Gemini keeps everything (sign-in, settings, conversations) in a
folder called .gemini inside its "home", and GEMINI_CLI_HOME picks that home. The default account is
~/.gemini and sets nothing; another account's home is its own folder (e.g. ~/.claude-accounts/work-gemini),
so its files live in <home>/.gemini. Sources for everything here are listed in docs/gemini.md.

Where things are, inside an account's .gemini folder:
  projects.json                          {"projects": {folder: short name}}: one short name per working folder
  tmp/<short name>/.project_root          that folder's path
  tmp/<short name>/chats/session-<UTC yyyy-mm-ddThh-mm>-<first 8 of the session id>.jsonl
                                          one conversation (below); helpers' runs are in chats/<session id>/
  settings.json, oauth_creds.json, google_accounts.json      sign-in

A conversation file is JSON lines. The first is the header {"sessionId", "projectHash", "startTime",
"lastUpdated", "kind"}. Then: a message {"id", "timestamp", "type": "user" | "gemini" | "info" | "error" |
"warning", "content", ...}; a line with the same id again replaces that message (Gemini rewrites a reply
as it streams and as its tool calls finish); {"$set": {...}} changes the header (title: "summary");
{"$patch": {"updates", "removeIds", "orderIds"}} edits messages in place; {"$rewindTo": id} drops that
message and everything after it. Older Gemini versions wrote one .json file holding everything and
rewrote it whole each turn; read() handles both.

Gemini writes no file per running session, so sessions() finds the program's processes, reads the session
id from its command line (the app always passes --session-id or --resume), and tells working from waiting
by the terminal title Gemini sets (✦ working, ✋ needs an answer, ◇ ready), falling back to the
conversation file when there is no title to read.
"""
import collections
import glob
import json
import os
import re
import shlex
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path

from .common import HOME, close_turn, link_kind, link_label, LINK, NAMED, see, SEEN_EXT, stamp, reset, EVENTS_PER_TURN

NAME = "gemini"
LABEL = "Gemini"
# None of: live multiple-choice questions read off its screen (questions), side questions (aside), Claude's
# / commands (slash), Remote Control (remote), cost per session (cost), hosting the manager (manager).
FEATURES = set()
host = None     # the launcher module, set by engines.bind()
DEFAULT_HOME = os.path.join(HOME, ".gemini")
FIRST_AT_DEFAULT = True     # the first Gemini account is Gemini's own ~/.gemini, with nothing set
# COPY stays empty: an account's files live in <home>/.gemini, not in <home> where "Same settings as …" would put them.
# How the app starts the program: `gemini` from the terminal's PATH (npm or Homebrew put it in /opt/homebrew/bin
# or /usr/local/bin). VIBE_GEMINI_BIN names another one (the tests use a copy installed in a scratch folder).
BIN = os.environ.get("VIBE_GEMINI_BIN") or "gemini"
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


# ---------------------------------------------------------------- accounts
def _home(account):
    return os.path.realpath(os.path.expanduser(account.get("home") or DEFAULT_HOME))


def cli_home(account):
    """The folder GEMINI_CLI_HOME names for this account: the one that holds its .gemini folder."""
    h = _home(account)
    return os.path.dirname(h) if os.path.basename(h) == ".gemini" else h


def data(account):
    """The account's .gemini folder."""
    h = _home(account)
    return Path(h if os.path.basename(h) == ".gemini" else os.path.join(h, ".gemini"))


def is_default(account):
    return cli_home(account) == os.path.realpath(HOME)


def env(account):
    """The environment variables that run `gemini` under this account ({} for the default one)."""
    return {} if is_default(account) else {"GEMINI_CLI_HOME": cli_home(account)}


def signed_in(account):
    """{"in", "who", "plan"} from the account's own files (no program is run). Gemini keeps a Google sign-in in
    oauth_creds.json (or, with GEMINI_FORCE_ENCRYPTED_FILE_STORAGE, gemini-credentials.json), the Google account's
    address in google_accounts.json, and the chosen way of signing in in settings.json. It keeps no record of the
    plan (Pro, Ultra), so "plan" stays empty (the page would add the word "plan" to whatever is there)."""
    d = data(account)
    try:
        settings = json.loads((d / "settings.json").read_text())
    except (OSError, ValueError):
        settings = {}
    kind = str((((settings.get("security") or {}).get("auth") or {}).get("selectedType")) or "") if isinstance(settings, dict) else ""
    who = ""
    try:
        who = str(json.loads((d / "google_accounts.json").read_text()).get("active") or "")
    except (OSError, ValueError, AttributeError):
        pass
    if (d / "oauth_creds.json").is_file() or (d / "gemini-credentials.json").is_file():
        return {"in": True, "who": who, "plan": ""}
    if kind in ("gemini-api-key", "vertex-ai", "compute-default-credentials"):
        return {"in": True, "who": {"gemini-api-key": "an API key", "vertex-ai": "Vertex AI"}.get(kind, "a Google Cloud login"), "plan": ""}
    return {"in": False, "who": "", "plan": ""}


# ---------------------------------------------------------------- starting
def start_command(account, label, cwd, prompt_file=None, resume=None, fork=False, extra="", code=False):     # code: Claude only, ignored here
    """The shell command that starts (or reopens) a Gemini CLI agent under this account.

    A new agent is given its session id up front (--session-id), so the app knows which conversation file is
    its own from the first second. Gemini has no option to name a session: CLI_TITLE puts the label in its
    terminal title, and VIBE_TITLE carries it exactly (sessions() reads it back from the process).
    Gemini can't reopen a conversation as a copy, so fork=True copies the conversation file under a new id
    first (the original is not touched) and reopens the copy."""
    pre = "".join(f"{k}={shlex.quote(v)} " for k, v in env(account).items())
    pre += f"CLI_TITLE={shlex.quote(label)} VIBE_TITLE={urllib.parse.quote(label, safe='')} "
    if resume and fork:
        resume = copy_conversation(account, resume) or resume
    if resume:
        cmd = f"{BIN} --resume {shlex.quote(resume)}"
    else:
        cmd = f"{BIN} --session-id {uuid.uuid4()}"
    if extra.strip():
        cmd += " " + extra.strip()
    # The opening instruction goes in with -i (run it, then stay open). Not on a reopened conversation: there
    # Gemini 0.71 records an -i message in a second, headerless file, so it would be lost from the conversation.
    if prompt_file and not resume:
        cmd += f' -i "$(cat {shlex.quote(str(prompt_file))})"'
    return pre + cmd


def copy_conversation(account, sid):
    """Copy a conversation under a new session id, in the same project folder. Returns the new id, or None."""
    src = transcript_path(account, sid)
    if not src or src.suffix != ".jsonl":
        return None
    try:
        lines = src.read_text().splitlines(True)
        head = json.loads(lines[0])
    except (OSError, ValueError, IndexError):
        return None
    new = str(uuid.uuid4())
    head.update(sessionId=new, startTime=time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()))
    body = [x for x in lines[1:] if not x.startswith('{"$set":{"sessionId"')]
    name = time.strftime("session-%Y-%m-%dT%H-%M-", time.gmtime()) + new[:8] + ".jsonl"
    try:
        (src.parent / name).write_text(json.dumps(head, separators=(",", ":")) + "\n" + "".join(body))
    except OSError:
        return None
    _paths.pop(new, None)
    return new


def rules_option(path):
    """Gemini has no option that adds a file to its standing instructions for one session. Its two ways are
    GEMINI.md files (in ~/.gemini or in the project folders, which the app would have to write into) and
    GEMINI_SYSTEM_MD, which replaces Gemini's own core instructions instead of adding to them. Neither is a
    clean fit, so the working rules are not given to Gemini agents."""
    return ""


def worktree_option(slug):
    """Gemini's -w needs `experimental.worktrees` switched on in its settings, so it is not used: two Gemini
    agents in one repo share the folder."""
    return ""


# ---------------------------------------------------------------- finding running sessions
_procs = {}         # pid -> what never changes about it: {"start", "home", "title", "cwd", "sid", "resume", "bot"}
_paths = {}         # session id -> (account .gemini folder, conversation file)
_since = {}         # pid -> (state, when it last changed)
_tails = {}         # conversation file -> ((mtime, size), state from its last lines)
SUBCOMMANDS = {"mcp", "extensions", "extension", "skills", "skill", "hooks", "hook", "gemma", "models"}
ONE_SHOT = {"-p", "--prompt", "--list-sessions", "--delete-session", "-l", "--list-extensions", "--list-models",
            "-v", "--version", "-h", "--help", "--acp", "--experimental-acp"}


def _is_gemini(args):
    """Is this command line the Gemini CLI itself (node .../gemini …, or the copy it relaunches with more memory)?
    Returns the index of the program's own path among the words, or -1."""
    for i, w in enumerate(args[:4]):
        base = os.path.basename(w)
        if base in ("gemini", "gemini.js") or w.endswith(("/gemini-cli/dist/index.js", "/gemini-cli/bundle/gemini.js")):
            return i
        if i == 0 and base not in ("node", "nodejs") and not base.startswith("node"):
            return -1
    return -1


def _processes():
    """{pid: (ppid, words of its command line)} for every Gemini CLI process of this user."""
    out = {}
    for line in host.run(["ps", "-x", "-o", "pid=,ppid=,args="]).splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or "gemini" not in parts[2]:
            continue
        try:
            args = shlex.split(parts[2])
        except ValueError:
            args = parts[2].split()
        if _is_gemini(args) >= 0:
            out[int(parts[0])] = (int(parts[1]), args)
    return out


def _option(words, *names):
    for i, w in enumerate(words):
        for n in names:
            if w == n and i + 1 < len(words):
                return words[i + 1]
            if w.startswith(n + "="):
                return w[len(n) + 1:]
    return None


def _learn(pids, procs):
    """Fill _procs for processes seen for the first time: start time, account home, title, folder, session id."""
    new = [p for p in pids if p not in _procs]
    if not new:
        return
    joined = ",".join(str(p) for p in new)
    starts, envs, cwds = {}, {}, {}
    for line in host.run(["ps", "-o", "pid=,lstart=", "-p", joined]).splitlines():
        pid, _, when = line.strip().partition(" ")
        try:
            starts[int(pid)] = time.mktime(time.strptime(" ".join(when.split()), "%a %b %d %H:%M:%S %Y"))
        except (ValueError, OverflowError):
            pass
    for line in host.run(["ps", "eww", "-o", "pid=,command=", "-p", joined]).splitlines():
        pid, _, rest = line.strip().partition(" ")
        if pid.isdigit():
            envs[int(pid)] = rest
    cur = None
    for line in host.run(["lsof", "-a", "-d", "cwd", "-Fn", "-p", joined]).splitlines():
        if line.startswith("p") and line[1:].isdigit():
            cur = int(line[1:])
        elif line.startswith("n") and cur:
            cwds[cur] = line[1:]
    for pid in new:
        words = procs[pid][1][_is_gemini(procs[pid][1]) + 1:]
        e = envs.get(pid, "")
        m = re.search(r"(?:^|\s)GEMINI_CLI_HOME=(\S+)", e) or re.search(r"(?:^|\s)HOME=(\S+)", e)     # no GEMINI_CLI_HOME: its own home
        t = re.search(r"(?:^|\s)VIBE_TITLE=(\S+)", e)
        sid, resume = _option(words, "--session-id"), _option(words, "--resume", "-r")
        _procs[pid] = {"start": starts.get(pid, time.time()), "home": os.path.realpath(m.group(1)) if m else os.path.realpath(HOME),
                       "title": urllib.parse.unquote(t.group(1)) if t else "", "cwd": cwds.get(pid, ""),
                       "sid": sid if sid and UUID.match(sid) else (resume if resume and UUID.match(resume) else ""),
                       "resume": resume is not None,
                       "bot": bool(ONE_SHOT & set(words)) or bool(words and words[0] in SUBCOMMANDS)}
    for pid in [p for p in _procs if p not in procs]:
        _procs.pop(pid, None)
        _since.pop(pid, None)


def project_dirs(d, cwd):
    """The folders under tmp/ that can hold a working folder's conversations (its short name, then the old hash)."""
    out = []
    try:
        short = json.loads((d / "projects.json").read_text()).get("projects", {})
    except (OSError, ValueError, AttributeError):
        short = {}
    for key in (cwd, os.path.realpath(cwd) if cwd else ""):
        if key and short.get(key):
            out.append(d / "tmp" / short[key])
    if cwd:
        import hashlib
        out.append(d / "tmp" / hashlib.sha256(cwd.encode()).hexdigest())
    return out


def _header(path):
    """The first line of a conversation file, as a dict ({} if it can't be read)."""
    try:
        with open(path, "rb") as f:
            first = f.readline(200_000)
        h = json.loads(first)
        return h if isinstance(h, dict) else {}
    except (OSError, ValueError):
        return {}


def _guess_sid(d, rec, taken):
    """A session started without an id on its command line (by hand, or `--resume latest`): the conversation
    file in its folder that was written to since the program started, newest first, not already claimed."""
    best = None
    for pd in project_dirs(d, rec["cwd"]):
        for f in glob.glob(str(pd / "chats" / "session-*.json*")):
            try:
                m = os.path.getmtime(f)
            except OSError:
                continue
            if m >= rec["start"] - 5 and (best is None or m > best[0]):
                sid = str(_header(f).get("sessionId") or "")
                if sid and sid not in taken:
                    best = (m, sid)
    return best[1] if best else ""


def _tail_state(path):
    """(state, now-text) from the last part of a conversation file: "working" while a message is waiting for its
    reply or a tool call is unfinished, else "waiting". For terminals whose title can't be read."""
    if not path:
        return "waiting", ""
    try:
        s = os.stat(path)
    except OSError:
        return "waiting", ""
    key = (s.st_mtime, s.st_size)
    hit = _tails.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    last = None
    try:
        with open(path, "rb") as f:
            f.seek(max(0, s.st_size - 400_000))
            lines = f.read().split(b"\n")
    except OSError:
        lines = []
    for raw in lines:
        if not raw.startswith(b'{"id"') and not raw.startswith(b'{"$rewindTo'):
            continue
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if "$rewindTo" in r:
            last = None
        elif r.get("type") in ("user", "gemini", "info", "error", "warning"):
            last = r
    out = ("waiting", "")
    if last and last.get("type") == "user":
        text = _text(last.get("content"))
        if any(isinstance(p, dict) and "functionResponse" in p for p in _parts(last.get("content"))) or not _ignored(text):
            out = ("working", "Thinking")
    elif last and last.get("type") == "gemini":
        busy = [c for c in last.get("toolCalls") or [] if isinstance(c, dict) and c.get("status") in OPEN]
        if busy:
            out = ("working", describe(busy[-1].get("name") or "", busy[-1].get("args"))[1])
    _tails[str(path)] = (key, out)
    return out


def _screen_state(name):
    """A first-run screen Gemini shows before its input box ("trust this folder?", "how will you sign in?"),
    as the label to show, or ""."""
    text = host.tmux("capture-pane", "-p", "-t", f"={name}:")
    if prompt_box(text.splitlines()) is not None:
        return ""               # its input box is showing (an earlier screen can still be in view above it)
    if "Do you trust the files in this folder" in text or "Do you trust this folder" in text:
        return "asking whether to trust this folder"
    if "How would you like to authenticate" in text or "Waiting for authentication" in text or "Sign in with Google" in text:
        return "showing its sign-in screen"
    return ""


TITLE = re.compile(r"^\s*(\S)\s+(.*?)\s*(?:\((.*)\))?\s*$")


def sessions(account):
    """Every running Gemini CLI session of this account, as the launcher's agent dicts."""
    procs = _processes()
    pids = [p for p, (ppid, _) in procs.items() if ppid not in procs]        # the relaunched copy is the same agent
    if not pids:
        _procs.clear()
        return []
    _learn(pids, procs)
    home, d = cli_home(account), data(account)
    mine = [p for p in pids if p in _procs and _procs[p]["home"] == home]
    if not mine:
        return []
    found = host.locate(mine)
    titles = dict(line.split("\t", 1) for line in host.tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_title}").splitlines()
                  if "\t" in line)
    taken = {r["sid"] for r in _procs.values() if r["sid"]}
    out, now = [], time.time()
    for pid in mine:
        rec = _procs[pid]
        if not rec["sid"]:
            rec["sid"] = _guess_sid(d, rec, taken)
            if rec["sid"]:
                taken.add(rec["sid"])
        dev, term, pane = found.get(pid, ("", None, ""))
        path = transcript_path(account, rec["sid"]) if rec["sid"] else None
        shown = titles.get(pane, "") if pane else (term[1] if term else "")
        m = TITLE.match(shown or "")
        glyph = m.group(1) if m else ""
        state, _ = _tail_state(path)
        label = "waiting for you" if state == "waiting" else "working"
        if glyph in ("✦", "⏲"):
            state, label = "working", "working"
        elif glyph == "✋":
            state, label = "waiting", "needs an answer in its terminal"
        elif glyph == "◇":
            state, label = "waiting", "waiting for you"
        if pane and state == "waiting" and not _has_prompts(path):
            label = _screen_state(pane) or label
        old = _since.get(pid)
        if not old or old[0] != (state, label):
            first = path.stat().st_mtime if path and not old and path.exists() else now
            _since[pid] = old = ((state, label), min(first, now))
        if pane:
            where = "this app"
        elif term:
            where = "Ghostty"
        else:
            where = host.app_of(pid)
        title = rec["title"] or (m.group(3) if m and m.group(3) and not term else "") or _summary(path) or \
            f"Gemini in {os.path.basename(rec['cwd']) or 'a folder'}"
        out.append({"pid": pid, "sid": rec["sid"], "kind": "interactive", "title": title,
                    "group": "working" if state == "working" else "waiting", "label": label,
                    "age": (now - old[1]) * 1000, "cwd": rec["cwd"], "dev": dev, "term": term[0] if term else "",
                    "where": where, "tmux": pane, "bg": False, "bot": rec["bot"]})
    out.sort(key=lambda a: (a["group"] != "waiting", -a["age"]))
    return out


def _has_prompts(path):
    """Has the person typed anything into this conversation yet? (Cheap: the size of the file says enough
    until the first message; the header and Gemini's own opening context are under a few kilobytes.)"""
    if not path:
        return False
    try:
        with open(path, "rb") as f:
            for raw in f:
                if raw.startswith(b'{"id"') and b'"type":"user"' in raw and b"<session_context>" not in raw[:400]:
                    return True
    except OSError:
        pass
    return False


def _summary(path):
    if not path:
        return ""
    hit = _past.get(Path(path))
    return (hit[1] or {}).get("title", "") if hit else ""


def transcript_path(account, sid):
    """The conversation file of a session: chats/session-…-<first 8 of its id>.jsonl (or .json from older Gemini
    versions) in any project folder of this account, the one whose header names this id."""
    if not sid:
        return None
    d = data(account)
    hit = _paths.get(sid)
    if hit and hit[0] == str(d) and os.path.exists(hit[1]):
        return Path(hit[1])
    best = None
    for f in glob.glob(str(d / "tmp" / "*" / "chats" / f"session-*-{glob.escape(sid[:8])}.json*")):
        if not f.endswith((".json", ".jsonl")):
            continue
        h = _header(f)
        if h.get("sessionId") == sid or (f.endswith(".json") and _legacy_id(f) == sid):
            size = os.path.getsize(f)
            if best is None or f.endswith(".jsonl") and not best[0].endswith(".jsonl") or size > best[1]:
                best = (f, size)
    if not best:
        return None
    _paths[sid] = (str(d), best[0])
    return Path(best[0])


def _legacy_id(f):
    try:
        return str(json.loads(Path(f).read_text()).get("sessionId") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def model_label(mid):
    """gemini-3.8-flash -> Gemini 3.8 Flash"""
    words = [w for w in str(mid or "").split("-") if w]
    return " ".join(w if w[:1].isdigit() else w.capitalize() for w in words)


def prompt_box(lines):
    """What is in Gemini's input box on a screen (lines of `tmux capture-pane`), or None if no input box is shown.
    The box is a line starting with its prompt sign (> normally, ! in shell mode, * in auto-approve mode,
    (r:) while searching) between a top edge (a row of ▄, or ╭── in older versions) and a bottom edge (▀ or ╰──),
    with longer messages carrying on in the lines below. An empty box shows grey hint text instead."""
    edge_top = lambda l: l.strip() and (set(l.strip()) == {"▄"} or l.strip().startswith("╭─"))
    edge_bottom = lambda l: l.strip() and (set(l.strip()) == {"▀"} or l.strip().startswith("╰─"))
    for i in range(len(lines) - 1, 0, -1):
        m = PROMPT.match(lines[i])
        if not m or not edge_top(lines[i - 1]):
            continue
        text, rest = [m.group(2)], None
        for j in range(i + 1, len(lines)):
            if edge_bottom(lines[j]):
                rest = lines[j + 1:]
                break
            text.append(lines[j].strip().strip("│").strip())
        if rest is None or any(c in line for line in rest for c in "╭╰│▄▀"):
            return None         # Gemini shows his earlier messages in the same kind of box: the input box is the
                                # last thing on screen above the status line, so with anything boxed below, it is hidden
        out = "\n".join(text).strip()
        return "" if out.startswith(HINTS) else out
    return None


PROMPT = re.compile(r"^\s*│?\s?(>|!|\*|\(r:\))\s(.*?)\s*│?\s*$")
HINTS = ("Type your message", "Type your shell command", "Press 'i' for INSERT", "Press 'Esc' for NORMAL")


# ---------------------------------------------------------------- reading a conversation
OPEN = ("scheduled", "validating", "executing", "awaiting_approval")


def describe(name, args):
    """What a step was, in words a non-programmer reads: (group shown in a turn's summary, what it is doing now)."""
    a = args if isinstance(args, dict) else {}
    base = lambda *ks: next((os.path.basename(str(a[k])) for k in ks if a.get(k)), "") or "a file"
    if name == "run_shell_command":
        return "commands", str(a.get("description") or "Running a command").strip()
    if name in ("read_file", "read_many_files"):
        return "files read", "Reading " + (base("file_path", "absolute_path", "path") if name == "read_file" else "several files")
    if name in ("glob", "grep_search", "search_file_content", "list_directory"):
        return "searches", "Searching the project"
    if name in ("replace", "edit"):
        return "edits", "Editing " + base("file_path", "absolute_path")
    if name == "write_file":
        return "edits", "Writing " + base("file_path", "absolute_path")
    if name in ("invoke_agent", "codebase_investigator", "delegate_to_agent"):
        return "helpers briefed", "Briefing a helper"
    if name == "google_web_search":
        return "web lookups", "Searching the web: " + str(a.get("query") or "")[:80]
    if name == "web_fetch":
        url = re.search(r"https?://[^\s]+", str(a.get("prompt") or a.get("url") or ""))
        return "web lookups", "Reading " + (urllib.parse.urlsplit(url.group(0)).netloc if url else "a web page")
    if name == "ask_user":
        return "questions", "Asking you a question"
    if name == "activate_skill":
        return "skills", f"Running the {a.get('name') or ''} skill".replace("  ", " ")
    if name in ("write_todos",) or name.startswith("tracker_"):
        return "plans", "Updating its to-do list"
    if name in ("save_memory",):
        return "other steps", "Saving a memory"
    if "__" in name:            # an MCP server's tool: server__tool
        server, _, verb = name.partition("__")
        return f"{server} calls", f"Using {server}: {verb.replace('_', ' ')}".strip(": ")
    return "other steps", name.replace("_", " ")


def given(name, args):
    """What a step was given, to show under it."""
    a = args if isinstance(args, dict) else {}
    short = lambda k: str(a.get(k) or "").replace(HOME, "~")
    if name == "run_shell_command":
        return short("command")
    if name in ("read_file", "write_file", "replace", "edit"):
        return short("file_path") or short("absolute_path")
    if name == "read_many_files":
        return ", ".join(str(p) for p in (a.get("paths") or a.get("include") or []))
    if name in ("grep_search", "search_file_content"):
        return f'"{a.get("pattern") or ""}" in {short("path") or short("dir_path") or "the project"}'
    if name == "glob":
        return short("pattern")
    if name == "google_web_search":
        return str(a.get("query") or "")
    if name == "web_fetch":
        return str(a.get("prompt") or a.get("url") or "")
    try:
        return json.dumps(a, ensure_ascii=False) if a else ""
    except (TypeError, ValueError):
        return ""


def _parts(content):
    if isinstance(content, str):
        return [{"text": content}]
    if isinstance(content, dict):
        return [content]
    return [p for p in content if isinstance(p, dict)] if isinstance(content, list) else []


def _text(content):
    return "".join(str(p.get("text") or "") for p in _parts(content) if not p.get("thought"))


def _ignored(text):
    """What Gemini itself does not count as something the person said (its opening context, / commands)."""
    t = text.strip()
    return not t or t.startswith(("/", "?", "<session_context>", "<hook_context>"))


def _trim(msg):
    """A message as kept in memory: big tool inputs and results cut down (only an excerpt is ever shown)."""
    msg = dict(msg)
    calls = []
    for c in msg.get("toolCalls") or []:
        if not isinstance(c, dict):
            continue
        c = {k: c.get(k) for k in ("id", "name", "args", "status", "timestamp", "result", "resultDisplay") if k in c}
        if isinstance(c.get("args"), dict):
            c["args"] = {k: (v[:2000] if isinstance(v, str) else v) for k, v in c["args"].items()}
        c["result"] = _result_text(c.get("result"), c.get("resultDisplay"))
        c.pop("resultDisplay", None)
        calls.append(c)
    if calls:
        msg["toolCalls"] = calls
    elif "toolCalls" in msg:
        msg.pop("toolCalls")
    if isinstance(msg.get("content"), list):
        parts = []
        for p in msg["content"]:
            if not isinstance(p, dict):
                continue
            if "functionResponse" in p:
                fr = p["functionResponse"] if isinstance(p["functionResponse"], dict) else {}
                parts.append({"functionResponse": {"id": fr.get("id"), "name": fr.get("name"),
                                                   "response": {"output": _result_text([p], None)[0][:1500]}}})
            elif "inlineData" in p or "fileData" in p:
                parts.append({"inlineData": {}})
            else:
                parts.append(p)
        msg["content"] = parts
    if isinstance(msg.get("thoughts"), list):
        msg["thoughts"] = len(msg["thoughts"])         # only whether it paused to think is shown
    return msg


def _result_text(result, display):
    """(excerpt, error?) of a tool call's result as Gemini records it (a list of functionResponse parts)."""
    if isinstance(result, tuple):
        return result
    texts, err = [], False
    for p in result if isinstance(result, list) else []:
        fr = p.get("functionResponse") if isinstance(p, dict) else None
        resp = (fr or {}).get("response") if isinstance(fr, dict) else None
        if isinstance(resp, dict):
            if resp.get("error"):
                err = True
                texts.append(str(resp["error"]))
            elif resp.get("output") is not None:
                texts.append(str(resp["output"]))
        elif isinstance(p, dict) and p.get("text"):
            texts.append(str(p["text"]))
    if not texts and isinstance(display, str):
        texts.append(display)
    text = "\n".join(texts).strip()
    text = re.sub(r"^<untrusted_context>\n?|\n?</untrusted_context>$", "", text).strip()
    return (text[:1500] + ("…" if len(text) > 1500 else ""), err)


def _fold(g, rec):
    """Apply one line of a conversation file to the kept messages (Gemini's own rules for reading it back)."""
    msgs = g["msgs"]
    if not isinstance(rec, dict):
        return
    if isinstance(rec.get("$rewindTo"), str):
        ids = list(msgs)
        if rec["$rewindTo"] in msgs:
            for i in ids[ids.index(rec["$rewindTo"]):]:
                msgs.pop(i, None)
        else:
            msgs.clear()
    elif isinstance(rec.get("$patch"), dict):
        p = rec["$patch"]
        for up in ([p] if isinstance(p.get("id"), str) else []) + [u for u in p.get("updates") or [] if isinstance(u, dict)]:
            old = msgs.get(up.get("id"))
            if not old:
                continue
            if up.get("content") is not None:
                old["content"] = _trim({"content": up["content"]})["content"]
            for tc in up.get("toolCalls") or []:
                hit = next((c for c in old.get("toolCalls") or [] if c.get("id") == (tc or {}).get("id")), None)
                if hit and "result" in tc:
                    hit["result"] = _result_text(tc["result"], None)
        for rid in p.get("removeIds") or []:
            msgs.pop(rid, None)
        if isinstance(p.get("orderIds"), list):
            order = [i for i in p["orderIds"] if i in msgs]
            moved = [(i, msgs.pop(i)) for i in order]
            msgs.update(moved)
    elif isinstance(rec.get("id"), str):
        if rec["id"] in msgs:
            msgs[rec["id"]] = _trim(rec)       # same id again: that message, updated (keeps its place)
        else:
            msgs[rec["id"]] = _trim(rec)
            while len(msgs) > 4000:
                msgs.popitem(last=False)
    elif isinstance(rec.get("$set"), dict):
        s = rec["$set"]
        if isinstance(s.get("messages"), list):
            msgs.clear()
            for m in s["messages"]:
                if isinstance(m, dict) and isinstance(m.get("id"), str):
                    msgs[m["id"]] = _trim(m)
        g["meta"].update({k: v for k, v in s.items() if k != "messages"})
    elif isinstance(rec.get("sessionId"), str):
        g["meta"].update({k: v for k, v in rec.items() if k != "messages"})
        for m in rec.get("messages") or []:
            if isinstance(m, dict) and isinstance(m.get("id"), str):
                msgs[m["id"]] = _trim(m)


def _build(st, g):
    """Rebuild everything the app shows from the kept messages. Gemini changes earlier lines (a reply is
    rewritten as it streams, a tool call when it finishes), so the turns are made again from the start;
    message counts are small enough for that."""
    keep = {"offset": st["offset"], "_g": g}
    reset(st)
    st.update(keep)
    st["title"] = str(g["meta"].get("summary") or "")
    cwd = g.get("cwd", "")
    for m in g["msgs"].values():
        at = stamp(m.get("timestamp") or "")
        kind = m.get("type")
        if kind == "user":
            parts = _parts(m.get("content"))
            if any("functionResponse" in p for p in parts):
                for p in parts:
                    fr = p.get("functionResponse")
                    if isinstance(fr, dict):
                        _tool_result(st, fr.get("id"), ((fr.get("response") or {}).get("output") or "", False), at)
                continue
            shown = m.get("displayContent")
            text = (_text(shown) if shown else _text(m.get("content"))).strip()
            images = sum(1 for p in parts if "inlineData" in p or "fileData" in p)
            if _ignored(text) and not images:
                continue
            close_turn(st)
            st["seq"] += 1
            st["turns"].append({"id": st["seq"], "role": "you", "text": text[:12000], "at": at, "images": images})
            st["asked"], st["asked_at"] = text[:600], at
            st["now"], st["now_at"] = "Thinking", at
            st["prompts"] += 1
        elif kind == "gemini":
            _reply(st, m, at, cwd)
        elif kind == "info" and "cancelled" in _text(m.get("content")).lower():
            st["now"] = ""
            if st["cur"]:
                st["cur"]["stopped"] = True
            elif st["turns"] and st["turns"][-1]["role"] == "agent":
                st["turns"][-1]["stopped"] = True
        elif kind == "error":
            close_turn(st)
            st["seq"] += 1
            st["turns"].append({"id": st["seq"], "role": "note", "at": at, "text": "Gemini reported a problem: " + _text(m.get("content"))[:600]})
            st["now"] = ""


def _reply(st, m, at, cwd):
    cur = st["cur"]
    if cur is None:
        st["seq"] += 1
        cur = st["cur"] = {"id": st["seq"], "role": "agent", "text": "", "notes": [], "tools": {}, "steps": 0,
                           "at": at, "end": at, "stopped": False, "events": [], "open": {}}
    events = cur["events"]
    cur["end"] = at or cur["end"]
    tokens = m.get("tokens") or {}
    if isinstance(tokens, dict) and tokens:
        st["ctx"] = int(tokens.get("input") or 0)
        st["out"] += int(tokens.get("output") or 0)
    if m.get("model"):
        st["model"] = str(m["model"])
    if at:
        minute = int(at // 60)
        st["pulse"][minute] = st["pulse"].get(minute, 0) + 1
    if m.get("thoughts"):
        events.append({"k": "think", "ms": 0, "at": at})
    text = _text(m.get("content")).strip()
    if text:
        events.append({"k": "say", "text": text[:6000], "at": at})
        if cur["text"]:
            cur["notes"].append(cur["text"][:400])
            del cur["notes"][:-10]
        cur["text"] = text[:16000]
        st["said"] = text
        st["now"], st["now_at"] = "", at
        for hit in NAMED.finditer(text):
            see(st, hit.group(1), cwd)
        for hit in LINK.finditer(text):
            url = hit.group(2) or hit.group(3)
            if len(url) > 600:
                continue
            try:
                kind = link_kind(url)
            except ValueError:
                continue
            old = st["links"].pop(url, None)
            st["links"][url] = {"url": url, "kind": kind, "at": at, "first": (old or {}).get("first") or at, "label": (hit.group(1) or (old or {}).get("label") or link_label(url)).strip("*` ")}
            while len(st["links"]) > 80:
                st["links"].popitem(last=False)
    for c in m.get("toolCalls") or []:
        name, args = str(c.get("name") or ""), c.get("args") or {}
        group, doing = describe(name, args)
        cat = stamp(c.get("timestamp") or "") or at
        ev = {"k": "tool", "name": name, "group": group, "what": doing[:200], "cmd": given(name, args)[:700], "at": cat}
        fp = args.get("file_path") or args.get("absolute_path") if isinstance(args, dict) else None
        if name in ("write_file", "replace", "edit") and fp:
            fp = str(fp) if os.path.isabs(str(fp)) else os.path.join(cwd, str(fp)) if cwd else str(fp)
            ev["path"] = fp
            if fp in st["files"]:
                st["files"].remove(fp)
            st["files"].append(fp)
        if name == "read_file" and fp and str(fp).lower().endswith(SEEN_EXT[:6]):
            see(st, str(fp), cwd)
        events.append(ev)
        if len(events) > EVENTS_PER_TURN:
            del events[:len(events) - EVENTS_PER_TURN]
            cur["cut"] = True
        cur["tools"][group] = cur["tools"].get(group, 0) + 1
        cur["steps"] += 1
        st["steps"] += 1
        if name in ("invoke_agent", "codebase_investigator", "delegate_to_agent"):
            st["helpers"] += 1
        res = c.get("result")
        if c.get("status") in OPEN:
            cur["open"][c.get("id") or f"call{st['steps']}"] = ev
            st["now"], st["now_at"] = doing[:160], cat
        else:
            if isinstance(res, tuple) and (res[0] or res[1]):
                ev["out"], ev["err"] = res[0], res[1] or c.get("status") == "error"
                if not ev["err"]:
                    ev.pop("err")
            elif c.get("status") == "error":
                ev["err"] = True
            if c.get("status") == "cancelled":
                cur["stopped"] = True
            if st["now"] == doing[:160]:
                st["now"] = ""


def _tool_result(st, cid, res, at):
    cur = st["cur"]
    ev = (cur.get("open") or {}).pop(cid, None) if cur else None
    if not ev:
        return
    ev["out"] = str(res[0])[:1500]
    if at and ev.get("at"):
        ev["took"] = max(0, at - ev["at"])


def read(path, st):
    """Fold what changed in a conversation file since last time into the session's state."""
    if not path:
        return st
    path = Path(path)
    try:
        s = path.stat()
    except OSError:
        return st
    g = st.get("_g")
    if path.suffix == ".json":                  # older Gemini: one JSON document, rewritten whole every turn
        key = (s.st_mtime, s.st_size, s.st_ino)
        if g and g.get("key") == key:
            return st
        try:
            doc = json.loads(path.read_text())
        except (OSError, ValueError):
            return st
        g = {"msgs": collections.OrderedDict(), "meta": {}, "key": key, "cwd": _cwd_of(path)}
        _fold(g, doc if isinstance(doc, dict) else {})
        st["offset"] = s.st_size
        _build(st, g)
        return st
    if not g or g.get("ino") != s.st_ino or s.st_size < st["offset"]:
        reset(st)                                # replaced (Gemini rewrites a broken file through a new one) or shorter
        g = st["_g"] = {"msgs": collections.OrderedDict(), "meta": {}, "ino": s.st_ino, "cwd": _cwd_of(path)}
    if s.st_size == st["offset"]:
        return st
    try:
        with open(path, "rb") as f:
            f.seek(st["offset"])
            data_ = f.read()
    except OSError:
        return st
    end = data_.rfind(b"\n") + 1
    if not end:
        return st
    st["offset"] += end
    for raw in data_[:end].split(b"\n"):
        if not raw.strip():
            continue
        try:
            _fold(g, json.loads(raw))
        except Exception as e:      # one odd line must not lose the lines after it
            print(f"gemini scan {path.name}: {e!r}", flush=True)
    _build(st, g)
    return st


def _cwd_of(path):
    """The working folder of a conversation file, from the .project_root file of its project folder."""
    try:
        return (Path(path).parent.parent / ".project_root").read_text().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------- past conversations
_past = {}      # conversation file -> ((mtime, size), entry or None)


def history(account):
    """Every past conversation of this account, for the History tab (only changed files are read again).
    Gemini deletes conversations older than 30 days by default (general.sessionRetention in its settings)."""
    out = []
    d = data(account)
    for f in glob.glob(str(d / "tmp" / "*" / "chats" / "session-*.json*")):
        path = Path(f)
        if path.suffix not in (".json", ".jsonl"):
            continue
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
    """One past conversation: where it ran, what it was about. None for helpers' runs and empty ones."""
    st = read(path, {"offset": 0, **_blank()})
    g = st.get("_g") or {}
    meta = g.get("meta") or {}
    if meta.get("kind") == "subagent" or not meta.get("sessionId"):
        return None
    yours = [t for t in st["turns"] if t["role"] == "you"]
    if not yours and not st["said"]:
        return None
    entry = {"sid": str(meta["sessionId"]), "title": str(meta.get("summary") or ""), "cwd": g.get("cwd") or "",
             "first": yours[0]["text"][:400] if yours else "", "last_prompt": st["asked"][:400], "cost": None,
             "last": s.st_mtime, "size": s.st_size, "via": "gemini"}
    entry["place"] = host.place(entry["cwd"]) if entry["cwd"] else ""
    entry["hay"] = " ".join((entry["title"], entry["first"], entry["last_prompt"], entry["place"])).lower()
    return entry


def _blank():
    from .common import new_scan
    return new_scan()
