"""Two things that come to the Manager tab from outside an agent's own conversation:

1. Slack messages for the user (DMs to him and mentions of him). The server has no Slack token and must not get one, so a
   check is a short headless Claude run that may use ONLY the read and search tools of the claude.ai Slack connector.
   The model only makes the tool calls it is told to make; the app reads the messages out of Slack's own tool results
   in the run's event stream, so no model ever retypes a message. A second run fetches each new message again by its
   channel and timestamp, and the two copies are compared.
2. Drafts an agent wrote for him to send to someone else. The reading run names where a draft starts and ends by
   quoting its first and last words; `cut()` finds those words in the agent's real reply and cuts the text out of it.

Nothing here posts, sends or schedules anything anywhere.
"""
import calendar
import hashlib
import html
import json
import re
import subprocess
import time

SLACK = "mcp__claude_ai_Slack__"
READ_TOOLS = ["slack_search_public_and_private", "slack_read_channel", "slack_read_thread", "slack_read_user_profile"]
WRITE_TOOLS = ["slack_send_message", "slack_send_message_draft", "slack_schedule_message", "slack_create_canvas", "slack_update_canvas"]
SINCE_FLOOR = calendar.timegm((2026, 6, 1, 0, 0, 0)) - 12 * 3600     # nothing from before June 2026, whatever the clock says
FIRST_LOOK = 24 * 3600            # the first check after he turns it on brings the last day's messages, not everything since June
OVERLAP = 3600                    # Slack's search can index a message a little late: each check looks back an hour further (the seen list stops repeats)
SYSTEM = "You are a fetcher. You make exactly the tool calls you are told to make, in order, and nothing else. You never write, post or send anything."


def norm_server(name):
    """A connector's name as it appears in its tools' names (claude.ai Rovo MCP 2 -> claude_ai_Rovo_MCP_2)."""
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_-]", "_", name)).strip("_")


def servers(claude_bin, env, cwd):
    """The names of every connector this Mac's Claude Code knows about (`claude mcp list`, no model run)."""
    try:
        p = subprocess.run([claude_bin, "mcp", "list"], capture_output=True, text=True, timeout=90, env=env, cwd=cwd, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in (p.stdout or "").splitlines():
        m = re.match(r"^(\S[^:]*?): \S", line)
        if m and not line.startswith(("Checking", "No MCP")):
            out.append(m.group(1).strip())
    return out


def command(claude_bin, model, prompt, known):
    """The headless run: no built-in tools, only the Slack read tools allowed, the Slack write tools refused by name, every
    other connector left out (so the run is cheap), and anything not on the allowed list refused without asking ("dontAsk":
    his own settings skip permission checks, which would otherwise let any tool the run has be used)."""
    deny = sorted({"mcp__" + norm_server(n) for n in known if norm_server(n) != "claude_ai_Slack"} | {SLACK + t for t in WRITE_TOOLS})
    return [claude_bin, "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose", "--tools", "",
            "--disable-slash-commands", "--no-session-persistence", "--permission-mode", "dontAsk", "--permission-prompts", "none", "--system-prompt", SYSTEM,
            "--allowedTools", *[SLACK + t for t in READ_TOOLS], "--disallowedTools", *deny]


def run(claude_bin, model, prompt, known, env, cwd, timeout=300):
    """One run. Returns {"calls": [(tool, input, result text)], "cost", "slack": connected?, "tools": what the run had,
    "strays": tools it tried that are not Slack reads, "error"}."""
    out = {"calls": [], "cost": 0.0, "slack": False, "tools": [], "strays": [], "error": ""}
    try:
        p = subprocess.run(command(claude_bin, model, prompt, known), capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        out["error"] = "The check took too long and was stopped."
        return out
    except OSError as e:
        out["error"] = f"The check could not start: {e}"
        return out
    uses = {}
    for line in (p.stdout or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "system" and d.get("subtype") == "init":
            out["tools"] = list(d.get("tools") or [])
            out["slack"] = any(s.get("name") == "claude.ai Slack" and s.get("status") == "connected" for s in d.get("mcp_servers") or [])
        elif d.get("type") == "assistant":
            for b in (d.get("message") or {}).get("content") or []:
                if b.get("type") == "tool_use":
                    uses[b.get("id")] = (b.get("name") or "", b.get("input") or {})
                    if not str(b.get("name") or "").startswith(SLACK) or b["name"][len(SLACK):] not in READ_TOOLS:
                        out["strays"].append(b.get("name") or "")
        elif d.get("type") == "user":
            for b in (d.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in uses:
                    c = b.get("content")
                    text = c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    name, inp = uses[b["tool_use_id"]]
                    out["calls"].append((name, inp, text, bool(b.get("is_error"))))
        elif d.get("type") == "result":
            out["cost"] = float(d.get("total_cost_usd") or 0)
            if d.get("is_error"):
                out["error"] = str(d.get("result") or "the run failed")[:300]
    if not out["tools"] and not out["error"]:
        out["error"] = ((p.stderr or "").strip().splitlines() or ["The check ended without starting."])[-1][:300]
    return out


def payload(text):
    """What a Slack tool returned: a JSON object whose "results" or "messages" field is the readable text."""
    try:
        d = json.loads(text)
        return str(d.get("results") or d.get("messages") or "") if isinstance(d, dict) else str(d)
    except ValueError:
        return text or ""


def unquote(lines):
    """Slack's tools print a message as "> " lines: the lines themselves."""
    return "\n".join(l[2:] if l.startswith("> ") else l[1:] if l.startswith(">") else l for l in lines).strip("\n")


def readable(raw):
    """Slack's own markup turned into what the message shows in Slack: @names, #channels, link text. Words are not touched."""
    t = re.sub(r"<@([A-Z0-9]+)\|([^>]+)>", r"@\2", raw)
    t = re.sub(r"<#([A-Z0-9]+)\|([^>]*)>", lambda m: "#" + (m.group(2) or m.group(1)), t)
    t = re.sub(r"<!(here|channel|everyone)(\|[^>]*)?>", r"@\1", t)
    t = re.sub(r"<!date\^[^|>]*\|([^>]*)>", r"\1", t)
    t = re.sub(r"<!subteam\^[A-Z0-9]+\|([^>]*)>", r"\1", t)

    def link(m):
        url, label = m.group(1), m.group(2)
        if not label or label == url or re.sub(r"^\w+://", "", url).rstrip("/") == label.rstrip("/"):
            return url
        return f"{label} ({url})"
    t = re.sub(r"<((?:https?|mailto):[^|>]+)(?:\|([^>]*))?>", link, t)
    return html.unescape(t)


def flat(text):
    """For comparing two reads of one message: the words only (Slack's tools differ in blank lines and quote marks)."""
    return " ".join(re.sub(r"^>[ \t]?", "", text, flags=re.M).split())


def results(text):
    """The messages in one search result: [{key, channel, where, kind, sender, sender_id, bot, at, ts, thread_ts, link, raw}]."""
    out = []
    for block in re.split(r"\n### Result \d+ of \d+\n", "\n" + payload(text))[1:]:
        block = block.split("\n---\n")[0]
        f = {}
        for k in ("Channel", "Participants", "From", "Time", "Message_ts", "Permalink"):
            m = re.search(r"^" + k + r": ?(.*)$", block, re.M)
            f[k] = m.group(1).strip() if m else ""
        m = re.search(r"^Text: ?\n?(.*)\Z", block, re.M | re.S)
        raw = unquote(m.group(1).rstrip().splitlines()) if m else ""
        ch = re.search(r"\(ID: ([A-Z0-9]+)\)", f["Channel"])
        who = re.match(r"^(.*?)\s*(?:<[^>]*>)?\s*\(ID: ([A-Z0-9]+)\)", f["From"])
        link = re.search(r"\((https?://[^)\s]+)\)", f["Permalink"].replace("\\/", "/"))
        ts = f["Message_ts"]
        if not (ch and ts and re.fullmatch(r"\d+\.\d+", ts)):
            continue
        cid = ch.group(1)
        name = f["Channel"].split(" (ID:")[0].strip()
        kind = "dm" if cid.startswith("D") else "group" if name.lower().startswith(("group", "mpdm")) or cid.startswith("G") and not name.startswith("#") else "channel"
        url = link.group(1).replace("\\/", "/") if link else ""
        thread = re.search(r"[?&]thread_ts=(\d+\.\d+)", url)
        sender = (who.group(1).strip() if who else "") or "Someone"
        out.append({"key": f"{cid}:{ts}", "channel": cid, "where": "a direct message" if kind == "dm" else ("a group message" if kind == "group" else name if name.startswith("#") else "#" + name),
                    "kind": kind, "sender": sender, "sender_id": who.group(2) if who else "", "bot": "[BOT]" in f["From"], "at": float(ts), "ts": ts,
                    "thread_ts": thread.group(1) if thread and thread.group(1) != ts else "", "link": url, "raw": raw})
    return out


def micro(ts, delta):
    """A Slack timestamp moved by a number of microseconds, as Slack writes them."""
    s, _, us = ts.partition(".")
    n = int(s) * 1_000_000 + int((us + "000000")[:6]) + delta
    return f"{n // 1_000_000}.{n % 1_000_000:06d}"


def search_prompt(me, after):
    calls = [{"query": f"to:<@{me}>", "channel_types": "im", "after": str(int(after)), "sort": "timestamp", "limit": 20, "include_context": False},
             {"query": f"<@{me}>", "channel_types": "public_channel,private_channel,mpim", "after": str(int(after)), "sort": "timestamp", "limit": 20, "include_context": False}]
    return ("Make these tool calls, in this order, with exactly these inputs:\n"
            + "\n".join(f"{i + 1}. slack_search_public_and_private {json.dumps(c)}" for i, c in enumerate(calls))
            + "\nIf a result says there is a next page (it gives a cursor), make the same call again with that cursor added, at most two more pages for each search."
            + "\nDo not summarise or repeat anything the tools return. When the calls are done, reply with only the word DONE.")


def fetch_prompt(msgs):
    """The second read: each new message again by its channel and timestamp, and the parent of each thread reply."""
    calls = []
    for m in msgs:
        if m["thread_ts"]:
            calls.append(("slack_read_thread", {"channel_id": m["channel"], "message_ts": m["thread_ts"], "oldest": micro(m["ts"], -1), "latest": micro(m["ts"], 1), "limit": 5}))
        else:
            calls.append(("slack_read_channel", {"channel_id": m["channel"], "oldest": micro(m["ts"], -1), "latest": micro(m["ts"], 1), "limit": 2}))
    return ("Make these tool calls, in this order, with exactly these inputs:\n" + "\n".join(f"{i + 1}. {t} {json.dumps(c)}" for i, (t, c) in enumerate(calls))
            + "\nDo not summarise or repeat anything the tools return. When the calls are done, reply with only the word DONE."), calls


def parent_of(text):
    """The parent message in a slack_read_thread result: (who, its text), or ("", "")."""
    body = payload(text)
    m = re.search(r"=== THREAD PARENT MESSAGE ===\n(.*?)(?:\n=== THREAD REPLIES|\Z)", body, re.S)
    if not m:
        return "", ""
    block = m.group(1)
    who = re.search(r"^From: (.*?)\s*(?:<[^>]*>)?\s*\(", block, re.M)
    lines = [l for l in block.splitlines() if l.startswith(">")]
    while lines and re.match(r"^> (Reactions|Files): ", lines[-1]):
        lines.pop()
    return (who.group(1).strip() if who else ""), unquote(lines)


def keep_out(m, me):
    """Why a found message is not brought to him, or "" to bring it."""
    if m["sender_id"] == me:
        return "his own"
    if m["bot"] or m["sender_id"] in ("USLACKBOT",):
        return "a bot"
    if re.search(r"<!(channel|here|everyone)\b", m["raw"]) and f"<@{me}" not in m["raw"]:
        return "an announcement to everyone"
    if m["at"] < SINCE_FLOOR:
        return "before June 2026"
    return ""


def digest(text):
    return hashlib.sha256(flat(text).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- drafts

QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "})


def _squash(s):
    """(the text with spaces collapsed, quotes and dashes made plain, markdown stars, backticks and quote marks dropped, lower case;
    for each of its characters, where it came from in the original)."""
    out, where, space, start = [], [], False, True
    for i, c in enumerate(s.translate(QUOTES)):
        if c == "\n":
            start = True
        elif c == ">" and start:              # a quote mark at the start of a line is layout, not a word
            continue
        elif not c.isspace():
            start = False
        if c in "*`":
            continue
        if c.isspace():
            if not space and out:
                out.append(" ")
                where.append(i)
            space = True
            continue
        space = False
        out.append(c.lower())
        where.append(i)
    return "".join(out).rstrip(), where


def _key(s):
    return _squash(s)[0].strip().strip("\"'>").strip()


def cut(reply, first, last):
    """The draft, cut out of the agent's own reply between its first words and its last words: (text, True). If either
    set of words is not in the reply, (the whole reply, False): never a retelling."""
    first, last = _key(first or ""), _key(last or "")
    if len(first) < 8 or len(last) < 8:
        return reply.strip(), False
    s, where = _squash(reply)
    a = s.find(first)
    if a < 0:
        return reply.strip(), False
    b = s.find(last, a)
    if b < 0:
        return reply.strip(), False
    i, j = where[a], where[b + len(last) - 1] + 1
    while i > 0 and not reply[i - 1].isspace():          # whole words: the start of the first one, the end of the last (its full stop)
        i -= 1
    while j < len(reply) and not reply[j].isspace():
        j += 1
    text = reply[i:j].strip()
    lines = text.split("\n")
    if len(lines) > 1 and all(l.startswith(">") or not l.strip() for l in lines[1:]):      # written as a quote block: the message, not the marks
        text = "\n".join(re.sub(r"^> ?", "", l) for l in lines)
    for o, c in (("“", "”"), ('"', '"')):        # the whole draft wrapped in one pair of quote marks
        if len(text) > 2 and text.startswith(o) and text.endswith(c) and text.count(c) == (2 if o == c else 1):
            text = text[1:-1].strip()
    return text, True


PLACES = ("slack", "email", "jira", "github", "other")


def place(where):
    w = str(where or "").strip().lower()
    return "github" if w in ("pr", "pull request", "github") else "email" if w in ("e-mail", "mail", "gmail") else w if w in PLACES else "other"
