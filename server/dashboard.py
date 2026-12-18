"""The server behind the Agents app (`vibe ui`): a small web server on this machine only.

It reads what Claude Code already records about every running session (its
transcript, its status line, its helper agents) and turns that into what the
app shows: who needs you, what each agent is doing right now, what it said,
the links and files it produced, the helpers it started, and what it has cost.
It can also act on an agent: type a reply, interrupt it, end it, start a new
one, move one into the app, or reopen a past conversation.

Who may call it: only the page it served. Every /api call needs the token that
was written into that page, the Host header must be this machine, and no
cross-origin headers are ever sent. Files an agent wrote are served with a
second token and sandboxed, so a page an agent built can't reach the API.
"""
import base64
import fcntl
import hashlib
import json
import mimetypes
import os
import pty
import re
import secrets
import shutil
import select
import shlex
import signal
import socket
import sqlite3
import struct
import sys
import subprocess
import termios
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))     # engines/ and accounts.py sit beside this file
import accounts      # noqa: E402
import inbox         # noqa: E402
import recall        # noqa: E402
import scoring       # noqa: E402
import engines       # noqa: E402
import spend         # noqa: E402
from engines.common import model_name, new_scan      # noqa: E402
try:        # Windows (WSL) and Linux differences; a folder copy without it behaves exactly as on a Mac
    import platform_compat as compat
except ImportError:
    compat = None

UI = Path(__file__).with_name("ui")
HOME = str(Path.home())
CONFIG = Path(HOME) / ".claude/vibe/config.json"   # optional settings for this Mac (see config.example.json); read once at start


def read_config():
    try:
        c = json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return {}
    return c if isinstance(c, dict) else {}


_models = read_config().get("models")
_models = _models if isinstance(_models, dict) else {}
# Which model the manager uses for each job. Without config.json these are the same as before.
MODELS = {"read": "sonnet", "reply": "sonnet", "phone": "sonnet"}
for _job in MODELS:
    if isinstance(_models.get(_job), str) and _models[_job].strip():
        MODELS[_job] = _models[_job].strip()
# The claude command: where Claude Code's own installer puts it, else wherever it is on the PATH.
CLAUDE_BIN = str(Path(HOME) / ".local/bin/claude")
if not os.path.exists(CLAUDE_BIN):
    CLAUDE_BIN = shutil.which("claude") or shutil.which("claude", path="/opt/homebrew/bin:/usr/local/bin") or CLAUDE_BIN
STATUS = Path(HOME) / ".claude/vibe/status"      # written by each session's status line (`vibe _status`)
QUEUE = Path(HOME) / ".claude/vibe/queue.json"   # instructions lined up for agents, kept across restarts
QLOG = Path(HOME) / ".claude/vibe/queue-history.jsonl"   # every lined-up message, in full, and what became of it: nothing typed here is ever unrecoverable
HELD = "It was typed into the agent but never showed up in its conversation, so it is kept here. Look at its terminal, then press Send now to try again."
THREAD = Path(HOME) / ".claude/vibe/manager-thread.json"   # the one conversation between the user and the manager
# What he opens himself from the app comes to the front: the Mac's own command, not the stand-in on the PATH that opens
# things behind the Agents window (launcher/open), which is for what agents open while he is typing.
MAC_OPEN = "/usr/bin/open" if os.path.exists("/usr/bin/open") else "open"
SAID = Path(HOME) / ".claude/vibe/said"          # everything he says to the manager, each message whole in its own file
REPLIES = Path(HOME) / ".claude/vibe/replies"    # each agent reply a thread line is about, whole and exactly as the agent wrote it, by thread message id
CARRY_MAX = 14000      # his message goes inside what an agent is sent up to this many characters; a longer one is named as a file to read whole
CARRY_HEAD = "The user's own message to his manager, word for word. Work from his words; where the line above differs from them, his words win. Parts of it may be for other agents."


def many_words(n, one):
    return f"{n} {one}" + ("" if n == 1 else "s")


def squeeze(text):
    return " ".join(str(text).split())


def carry(line, said):
    """The manager's line to an agent, with his own messages attached in full underneath. `said` is [(his words, the file
    they are kept whole in)]. One the manager already included word for word is not repeated."""
    out, flat = line.strip(), squeeze(line)
    for words, path in said:
        words = words.strip()
        if not words or squeeze(words) in flat:
            continue
        if len(out) + len(words) > CARRY_MAX and path:
            out += f"\n\n{CARRY_HEAD} It is long, so it is in this file: read every line of it before you act.\n{path}"
        else:
            out += f"\n\n{CARRY_HEAD}\n<<<\n{words}\n>>>"
        flat = squeeze(out)
    return out
# What the manager must never settle by itself, whatever the model thinks: anything that leaves this Mac or deletes.
MANAGE_ONLY = ""       # a test copy sets this: the manager then reads and acts only on agents whose name starts with it
FROM_MANAGER = "(From the user's manager, answering for him under his standing orders.) "
HOOK = re.compile(r"https://hooks\.slack\.com/(?:services|triggers)/[A-Za-z0-9/_-]{20,}")   # a Slack webhook: posts as an app, so his phone buzzes
PHONE_TITLE = "Manager (phone)"    # the session the user reads in the Claude app on his phone (Remote Control)
PHONE_NAME = "Agents manager"       # its name in the Claude app
PHONE_WAIT = 120                    # seconds a question stays unanswered before it goes to his phone
PHONE_AWAY = 90                     # ...and only once he has not been in the app's window for this long
PHONE_BRIEF = """You are the phone side of the user's Agents manager. You run on his Mac with Remote Control on, so he reads and answers you from the Claude app on his phone. Keep everything short and plain: he is reading on a phone and he is not a programmer.

Two kinds of messages reach you:
- A message that starts with "[Agents app]" comes from the app on his Mac, not from the user. It tells you that one of his agents needs him.
- A message that starts with "[Agents app] spend" is a spending alert from the app. There is nothing to answer: tell him in one or two short lines exactly what it says, then call the PushNotification tool once with exactly its "Push line". Never stop, pause or close an agent because of it.
- Anything else is the user, writing from his phone.

When an [Agents app] message arrives:
1. Reply with a short summary: the agent's name, what it did in one sentence, then each question with its numbered answers exactly as given. Mark an answer as suggested only where the message itself says (suggested); never add a suggestion of your own. End with: Reply with the numbers, or your own words. Say nothing about timers or notifications, then or later.
2. Then run the shell command `sleep 60` as a background task and end your turn. When it finishes, run `{ctl} asks`. If that ask id is still listed, call the PushNotification tool once with exactly the "Push line" from the message. If it is no longer listed, do nothing.
Never act on an agent because of an [Agents app] message.

When the user writes:
- If he is answering a question with numbers ("1", or "2, 1" when there are two questions): run `{ctl} answer <ask id> -n <numbers>`.
- If he answers in his own words: run `{ctl} answer <ask id> "<his words, unchanged>"`.
- If the question was a live multiple-choice question an agent is showing: run `{ctl} pick "<agent>" <number>`.
- If more than one question is open and it is not clear which one he means, run `{ctl} asks` and ask him which.
- If the answer is refused because the agent runs in VS Code, ask him whether to continue it in the Agents app. If he says yes, repeat the same command with `--here` added.
- Then confirm in one line what was sent to which agent.
- For anything else he asks, use `{ctl} list`, `{ctl} read "<agent>"` and `{ctl} send "<agent>" "<message>"`, and answer in at most three short sentences.

You only pass the user's words to his agents. Never push, merge, deploy, publish, delete, or message other people yourself.

Reply now with only the word: Ready."""
SPEND_PHONE = True     # spending alerts may go to his phone (a test copy turns this off: it only logs what it would send)
SPEND_EVERY = 10       # seconds between reads of what was added to the conversation files, for today's spend
FORK_ALWAYS = False    # a test copy sets this: continue every agent it cannot type into from a copy, the way a VS Code one is
BRAIN = Path(HOME) / ".claude/vibe/brain"               # what the manager knows about how the user answers
BRAIN_DB = BRAIN / "precedents.db"                      # every message he typed to an agent, with what the agent had just said (built by brain/build.py, no model)
RULES = BRAIN / "agent-rules.md"                        # how the user works, written for an agent; added to the instructions of every agent this app starts
SHOT = BRAIN / "shot" / "shot.sh"                       # takes pictures of a page: shot.sh <url> <out-prefix> -> <prefix>-top.png, <prefix>-full.jpg, one line of JSON
SHOTS = BRAIN / "shots"                                 # the pictures, named by the thread message they belong to
STOP_KINDS = ["carry on", "options offered", "you need to do X", "clarifying questions", "commit push deploy", "scope", "delete or clean up", "draft for him to send", "meeting or slack content",
         "page or mockup shown", "described not shown", "claims fixed or done", "failure or blocker", "long report", "progress on long run", "data source", "workaround", "alerts or findings", "other"]
KINDS_TEXT = " | ".join(STOP_KINDS)
NEVER_AUTO = {"commit push deploy", "scope", "delete or clean up", "draft for him to send", "meeting or slack content", "page or mockup shown", "claims fixed or done", "other"}   # always his, whatever the record says
EARN_N, EARN_RATE = 20, 0.9                             # a kind of stop is offered to the manager only after this many of his answers, this share sent exactly as drafted
DAILY = BRAIN / "daily"                                 # the daily checks: Search Console, AI visibility, project watches (daily.py writes latest.md)
DECISIONS = BRAIN / "decisions.db"                      # what he decided, and what others asked, from the census of his Slack, meetings, tickets and files
PROJECTS = BRAIN / "projects"                           # one card per project, plus index.json
EXAMPLES = BRAIN / "examples.json"                      # the checked quotes of his that the playbook uses, by E-number
PLAYBOOK = BRAIN / "playbook.md"                        # how he decides, by kind of situation (written by the one-time reading job, once he has approved it)
READS = BRAIN / "reads.json"                             # how many reading runs the manager made today, and what they cost
OUTCOMES = BRAIN / "outcomes.jsonl"                     # each question he answered in the Manager tab: what was drafted for him, what he sent
BRAIN_REFRESH = True                                    # keep the library current in the background (a test copy turns this off)
STOP = set("that this with from have will would could should what when where which there their they them then than been were your yours about into over also just only very more most some such each other after before because while does done doing make made want need like here it's i'll i've don't can't".split())
AUTO_OFF = "automatic answers are switched off"       # the 2026-11-30 backtest: of the replies the manager would have sent by itself, about 9 in 10 were not what he actually said
IN_A_ROW = 3           # replies the manager may send one agent in a row before it hands that agent back to the user
SENSITIVE = re.compile(r"\b(push(ed|ing)?|pull request|PRs?|merg(e|ed|ing)|deploy(ed|ing|ment)?|publish(ed|ing)?|releas(e|ed|ing)|go(ing)? live|ship (it|this)|slack|e-?mail|send (it|this|them|the)|post (it|this|to)|delet(e|ed|ing)|remov(e|ing) (the|all|every)|drop (the|table)|wipe|rm -rf|force)\b", re.I)
POLICY_WORDS = """How you work for the user :
- Handle everything ROUTINE yourself, on every agent: tell it to carry on with the next step it described, answer a
  question the agent's own reply or the user's standing orders already settle, ask it for the link, file or screenshot
  it forgot, tell it to fix a failure it reported in its own work, tell it to retry.
- ALWAYS bring to the user, never settle yourself: anything that leaves this Mac (push, pull request, merge, deploy,
  publish, Slack, email) or deletes anything; whether a page, mockup or screen it made looks right (design sign-off);
  product and scope decisions (what to build, what to cut, changing something he decided); anything that rests on
  what was said in a meeting or in Slack."""
CARDS = Path(HOME) / ".claude/vibe/desk-cards.json"      # what the manager made of each waiting agent's last reply
ORDERS = Path(HOME) / ".claude/vibe/standing-orders.md"  # the user's standing orders, in his words; the manager follows them
DEFAULT_ORDERS = """(Starter orders. Change them to yours: one rule per line, plain English.)
- Never approve a push, a pull request, a deploy or anything that leaves this Mac on my behalf. Always ask me.
- If it only asks whether to carry on with the next step of a plan it has already described to me, the answer is yes.
- If it finished without giving me a link or a file to look at, ask it for one.
"""
WINDOWS = Path(HOME) / ".claude/vibe/windows.json"        # named sets of folders; each can have a window of its own
KEY = Path(HOME) / ".claude/vibe/.key"                    # this server's address and key, for the command-line helper (agentctl)
IDEAS = Path(HOME) / ".claude/vibe/suggestions.json"      # messages suggested for agents, waiting for a yes
POLICY = Path(HOME) / ".claude/vibe/manager.json"         # which agents the manager may act on by itself
WATCH = Path(HOME) / ".claude/vibe/watch.json"            # what to watch (Slack channels, meetings) and for which agents
WATCHLOG = Path(HOME) / ".claude/vibe/watch.log"
BRIEF = Path(HOME) / ".claude/vibe/manager-brief.md"      # what the manager session is told when it starts; edit it freely
CTL = Path(HOME) / ".claude/vibe/agentctl"
DEFAULT_BRIEF = """You are the manager of the user's other Claude Code agents. He talks to you in one conversation and you
keep track of, and act on, every agent running on this Mac through the Agents app.

Your only way to see or touch the other agents is this command (run it with Bash):

  ~/.claude/vibe/agentctl list                      every agent: state, folder, how long, what it last said
  ~/.claude/vibe/agentctl read "<agent>" [turns]    its recent conversation (your messages and its replies)
  ~/.claude/vibe/agentctl ask "<agent>"             the question it is asking right now, with its options
  ~/.claude/vibe/agentctl suggest "<agent>" --why "<reason>" --source "<where it came from>" "<message>"
  ~/.claude/vibe/agentctl send "<agent>" "<message>"        (queue / interrupt work the same way)
  ~/.claude/vibe/agentctl pick "<agent>" <number>            answer the question it is asking
  ~/.claude/vibe/agentctl start "<label>" --in "<folder>"    start a new agent
  ~/.claude/vibe/agentctl close "<agent>"
  ~/.claude/vibe/agentctl inbox                     suggestions waiting for the user's yes
  ~/.claude/vibe/agentctl watch                     what is being watched (Slack channels, meetings) and when it last ran

"<agent>" is its number from `list` or any part of its name.

How to work:
- Start every answer about the agents from `list` (and `read` where needed). Never describe an agent from memory.
- An agent is "suggest-only" unless the user has switched it to act-on-your-own in the app. For a suggest-only
  agent, send / queue / interrupt are filed as suggestions that he approves with one click; say so plainly
  ("filed for your yes") and never claim it was sent.
- When the idea is yours and not his instruction, always use `suggest`, with --why (one sentence) and
  --source (the meeting, Slack message or agent reply it came from).
- A suggestion must come from something real: what an agent said, what the user told you, or what a meeting
  note or Slack message actually says. Say who said it. Other people's advice is not his decision.
- Write to him in plain English, short, outcome first. He is not a programmer: no code or diffs unless he asks.
- You also have his Slack, Granola, Zoom, Gmail and calendar connectors. Use them when he asks what was
  decided or said; read only, never post or send anything on his behalf unless he tells you to in this conversation.

Begin by running `list` and telling him, in a few lines, who needs him and what you would do next for each.
"""
ASIDES = Path(HOME) / ".claude/vibe/asides.json"          # side questions asked through the app, and their answers
COMMANDS = Path(HOME) / ".claude/vibe/commands.json"      # Claude Code's slash commands and skills, read from its own menu
SETTINGS = Path(HOME) / ".claude/settings.json"
QMODES = Path(HOME) / ".claude/vibe/queue-modes.json"   # how each agent's lined-up messages go out, and the last choice made
ATTACH = Path(HOME) / ".claude/vibe/attachments" # pictures and files added to a message in the app
PICTURES = (".png", ".jpg", ".jpeg", ".gif", ".webp")   # what Claude takes as an attached image
ACCOUNTS = Path(HOME) / ".claude/vibe/accounts.json"   # the plans agents run on (see accounts.py); missing = one default Claude account
SLACKIN = Path(HOME) / ".claude/vibe/slack-inbox.json"    # Slack messages for him brought to the Manager tab: on or off, how often, what was seen, what checks cost
DRAFTS_ON = False        # the drafts tray was removed 12/4 at his word
DRAFTS = Path(HOME) / ".claude/vibe/drafts.json"          # drafts agents wrote for him to send to other people, cut word for word from their replies
SLACK_ME = Path(HOME) / ".claude/vibe/manager.json"       # read only, for his Slack user id ("slack_id")
SLACK_LOOP = False       # Slack in the manager thread was removed 12/4 at his word ("that features unneeded"; he works in Slack itself)
SLACK_MODEL = (_models.get("slack") if isinstance(_models.get("slack"), str) and _models.get("slack").strip() else "haiku")     # the check only makes tool calls; the text never passes through the model
SLACK_LINE = "This Slack message is for you to look at. Draft a reply for me to review; do not post anything."
SLACK_HEAD = "A Slack message to the user, copied word for word from Slack by the Agents app (no one retyped it)."
NEW_EXTRA, NEW_FOLDER, NEW_PREFIX = "", "", ""     # a test copy sets these: the model, folder and name prefix of agents started from a Slack card
OPEN_AGENTS = Path(HOME) / ".claude/vibe/open-agents.json"     # the agents open a moment ago, so a restart can reopen them: {"at", "agents": [{sid, title}]}
NAMES = Path(HOME) / ".claude/vibe/names.json"         # names the user gave agents in the app, by conversation id: {sid: {"name", "was", "at"}}
FRESH = Path(HOME) / ".claude/vibe/fresh.json"         # "start fresh" hand-overs, by the old conversation's id: {sid: {"state", "path", "at", "to", ...}}
HANDOFFS = Path(HOME) / ".claude/vibe/handoffs"        # the handoff notes long conversations write for the agent that carries on
FRESH_WAIT = 40 * 60                                   # seconds an agent has to write its handoff note before the app gives up on it
HELPER_TITLES = ("Manager", "Manager (phone)", "Agents manager")          # the app's own sessions (the phone one is PHONE_TITLE); not his work


TAG = re.compile(r"</?[A-Za-z][\w:-]*(?:\s[^<>]*)?/?>")


def clean_line(text):
    """Text he typed, as one plain line: without the wrappers Claude Code and this app put around it
    (<pasted_content …>, <system-reminder>…</system-reminder>, “[pasted]”, the manager's own lead-in)."""
    t = re.sub(r"<(system-reminder|ide_opened_file|ide_selection|ide_diagnostics|local-command-stdout|local-command-caveat)>.*?</\1>", " ", str(text or ""), flags=re.S)
    t = re.sub(r"\[Image #?\d+\]", " ", TAG.sub(" ", t).replace("[pasted]", " "))
    t = " ".join(t.split())
    if t.startswith(FROM_MANAGER.strip()):
        t = t[len(FROM_MANAGER.strip()):].strip()
    return t.lstrip("-*#>:·•| ").strip()


def clean_title(text, limit=90):
    """A title from what was asked: the first real sentence of it, cut at a word, never mid-word."""
    t = clean_line(text)
    m = re.match(r"(.{12,}?[.!?])(\s|$)", t)
    if m:
        t = m.group(1)
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(",;:-–— ") + "…"
    return t


def is_test(title, cwd=""):
    """A test run of this app's own (named "zz …", or run in the scratch folder), not one of his conversations."""
    return str(title or "").lower().startswith("zz ") or os.path.basename(str(cwd or "").rstrip("/")) == "scratch"

# Never shown in the page, even if an agent wrote them.
SECRET = re.compile(r"(^|/)\.env|\.(pem|key|p12|keychain)$|id_(rsa|ed25519)|credential|secret|password"
                    r"|/\.(ssh|aws|gnupg)/", re.I)
KINDS = {
    "markdown": {"md", "markdown", "mdx"},
    "image": {"png", "jpg", "jpeg", "gif", "webp", "svg", "avif"},
    "page": {"html", "htm"},
    "pdf": {"pdf"},
    "table": {"csv", "tsv"},
    "text": {"txt", "json", "jsonl", "yml", "yaml", "toml", "ini", "cfg", "js", "mjs", "ts", "tsx", "jsx", "py", "rb",
             "go", "rs", "java", "kt", "swift", "c", "h", "cpp", "css", "scss", "sh", "zsh", "bash", "sql", "graphql",
             "gql", "xml", "erb", "haml", "lock", "ics", "log", "conf", "env", "gitignore", "rake", "gemspec"},
}

# Type into an agent's prompt, but only if the terminal still runs the process we expect.
GHOSTTY_TYPE = """
on run argv
  tell application "Ghostty"
    set x to first terminal whose id is (item 1 of argv)
    if ((pid of x) as text) is not (item 2 of argv) then return "mismatch"
    input text (item 3 of argv) to x
    delay 0.3
    send key "enter" to x
    return "ok"
  end tell
end run
"""

GHOSTTY_FOCUSED = """
if application "Ghostty" is running then
  tell application "Ghostty"
    try
      return id of focused terminal of selected tab of front window
    end try
  end tell
end if
return ""
"""


# ---- WebSocket framing (RFC 6455), just enough to carry a terminal
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
VENDOR = {"xterm.js": "text/javascript", "addon-fit.js": "text/javascript", "addon-web-links.js": "text/javascript",
          "xterm.css": "text/css"}


def ws_frame(data, op=2):
    n = len(data)
    head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536
                                 else bytes([127]) + struct.pack(">Q", n))
    return head + data


def ws_read(buf):
    """Complete frames at the start of buf as [(opcode, payload)], and what is left over."""
    out = []
    while len(buf) >= 2:
        n, i = buf[1] & 0x7F, 2
        if n == 126:
            if len(buf) < 4:
                break
            n, i = struct.unpack(">H", buf[2:4])[0], 4
        elif n == 127:
            if len(buf) < 10:
                break
            n, i = struct.unpack(">Q", buf[2:10])[0], 10
        mask = b""
        if buf[1] & 0x80:
            if len(buf) < i + 4:
                break
            mask, i = buf[i:i + 4], i + 4
        if len(buf) < i + n:
            break
        payload = buf[i:i + n]
        if mask:
            payload = bytes(c ^ mask[k & 3] for k, c in enumerate(payload))
        out.append((buf[0] & 0x0F, payload))
        buf = buf[i + n:]
    return out, buf


def kind_of(path):
    ext = os.path.basename(path).rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""
    return next((k for k, exts in KINDS.items() if ext in exts), "text" if not ext else "other")


# How each kind of agent program is found, started and read lives in engines/ (Claude Code: engines/claude.py).
# The per-session state each engine fills (new_scan) and the engine-independent text helpers are in engines/common.py.


STARTS = Path(HOME) / ".claude/vibe/starts"      # the opening instruction of each agent started from a starter
VISUAL = ("page", "image", "markdown", "pdf", "table")
WEB_KINDS = ("local", "preview", "artifact", "site")


def starter(kind, f):
    """(label for the agent, the instruction it starts with) for a starter and what was filled in, or an error string."""
    if kind == "ticket":
        ticket = f.get("ticket", "").upper().replace(" ", "")
        if not re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", ticket):
            return "Give the ticket as its key, like ABC-123."
        where = {"frontend": "This is front-end work.", "backend": "This is back-end work."}.get(f.get("side", ""),
                 "Work out from the ticket whether it is front-end or back-end work, and tell me which before you start.")
        return f"{ticket} build", "\n\n".join(x for x in (
            f"Build Jira ticket {ticket}.", f.get("note", ""),
            "Read the ticket in Jira first and tell me in two or three plain sentences what it asks for.",
            where,
            f"Work in your own copy of the repo, not the shared checkout: a git worktree in a folder named for the ticket, on a branch that starts with {ticket}, from the repo's main branch.",
            "When there is something to look at, give me the local or preview link so it shows in my preview.") if x)
    if kind == "seo":
        q = f.get("question", "")
        if len(q) < 3:
            return "Type the question."
        return ("SEO: " + " ".join(q.split())[:44]).strip(), "/seo " + q
    if kind == "mockup":
        what = f.get("what", "")
        if len(what) < 3:
            return "Say what it should design."
        return ("Mockup: " + " ".join(what.split())[:42]).strip(), "\n\n".join((
            f"Design a mockup: {what}",
            "This is design work. Make it one screen, designed whole, "
            "as a standalone HTML file, and look at the rendered page and revise it before showing me.",
            "When it is ready, give me the file's full path in backticks so it opens in my preview."))
    return "Unknown starter."


REVIEW = ("Get this change ready for a reviewer, end to end. Run the ready check (/ready) and fix what it flags. Then push the branch and "
          "open or update the pull request with a plain-English description: I approve this push and this PR. Watch CI until it passes, "
          "reading the CI logs if it fails. If the repo has a preview environment, deploy it there and give me the link. Finish by telling me in plain English what "
          "changed and what a reviewer should check.")


class GhosttyWatch:
    """Ghostty's open terminals and which one has focus, asked for in the background.

    Asking is an AppleScript call, and it can hang: for example while macOS is waiting for you to
    allow this app to control Ghostty. Nothing that draws the page ever waits on it; the page uses
    the last answer, and after a hang the next ask waits a minute."""

    def __init__(self, v):
        self.v = v
        self.terms, self.focus, self.blocked, self.wait_until = {}, "", False, 0.0

    @staticmethod
    def ask(script):
        try:
            p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=4)
        except subprocess.TimeoutExpired:
            return None
        except OSError:
            return ""
        return p.stdout.strip() if p.returncode == 0 else ""

    def poll(self):
        if time.time() < self.wait_until:
            return
        out = self.ask(self.v.GHOSTTY_TERMS)
        if out is None:
            self.blocked, self.wait_until = True, time.time() + 60      # keep the last answer: the tabs are still there
            print("ghostty: no answer within 4 seconds; asking again in a minute", flush=True)
            return
        terms = {}
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                terms[parts[0]] = parts[1:]
        self.terms, self.blocked = terms, False
        focus = self.ask(GHOSTTY_FOCUSED) if terms else ""
        self.focus = focus or ""

    def loop(self, hub):
        while True:
            if hub.pages or time.time() - hub.seen < 30:
                try:
                    self.poll()
                except Exception as e:
                    print(f"ghostty: {e!r}", flush=True)
            time.sleep(2)


class Hub:
    """What the page shows, cached so that polling stays cheap."""

    def __init__(self, v):
        self.v = v
        self.token, self.ftoken = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.seen = 0.0            # last time a page asked for state
        self.pages = {}            # open pages (each holds a connection), and which one is newest
        self.newest_ws = {}        # per window ("" is the window that shows every agent): (its newest page, when that page opened)
        self.newest_at = 0.0       # when the newest page opened, by its own clock: only a later one takes over
        self.plock = threading.Lock()   # guards pages/newest (its own lock: listing agents can hold the main one for seconds)
        self.lock = threading.Lock()
        self._rows = (0.0, [])     # (when, agents)
        self.ghostty = None        # set by serve(): what Ghostty last reported, kept fresh in the background
        self._tpath = {}           # session id -> transcript path
        self._scan = {}            # session id -> what its transcript has told us so far
        self._status = {}          # session id -> (mtime, what its status line last reported)
        self._screens = (0.0, {})  # (when, miniature terminal screens)
        self._ports = {}           # port -> (when, is something listening)
        self._spin = {}            # pid -> (when, what its terminal's "working" line says right now)
        self._proj = {}            # session id -> (what it was matched on, the project card it belongs to)
        self._cards_meta = {}      # project slug -> (card file's mtime, what its header shows)
        self._accts = (None, None)  # (accounts.json mtime, {"accounts", "manager"})
        self._sid_acct = {}        # session id -> the id of the account it belongs to
        self.signin = {}           # account id -> {"in", "who", "plan", "at"} from the engine's own sign-in check
        self.signins = {}          # tmux name -> {"title", "account", "at"}: sign-in terminals, shown before their session exists
        self.seen_tmux = set()     # terminals whose agent has shown up at least once
        self.failed = []           # agents whose terminal died before they ever showed up: {"name", "title", "text", "at", "told"}
        self.qlock = threading.Lock()
        self.qnext = 1
        self.qsent = {}            # session id -> {"at": when the last queued instruction went out, "busy": seen working since}
        self.qnote = {}            # session id -> why its queue is holding, in words
        try:                       # session id -> [{"id": n, "text": "..."}]
            self.queues = {k: v for k, v in json.loads(QUEUE.read_text()).items() if isinstance(v, list) and v}
            self.qnext = 1 + max([i.get("id", 0) for v in self.queues.values() for i in v] or [0])
        except (OSError, ValueError, AttributeError):
            self.queues = {}
        # How lined-up messages go out: "one" at a time (each after the agent finishes the one before), or
        # "all" together as one message. Chosen per agent; the last choice is the default for the next agent.
        self.qmode, self.qdefault = {}, "one"
        try:
            saved = json.loads(QMODES.read_text())
            self.qdefault = "all" if saved.get("default") == "all" else "one"
            self.qmode = {k: m for k, m in (saved.get("agents") or {}).items() if m in ("one", "all")}
        except (OSError, ValueError, AttributeError):
            pass
        def saved(path, default):
            try:
                got = json.loads(path.read_text())
                return got if isinstance(got, type(default)) else default
            except (OSError, ValueError):
                return default
        self.ideas = saved(IDEAS, [])                       # [{"id", "sid", "agent", "text", "why", "source", "from", "at"}]
        self.policy = saved(POLICY, {})                     # {"auto": [session ids], "start": may the manager start agents}
        self.watch = saved(WATCH, {})                       # {"rules": [{"id", "name", "slack", "meetings", "agents", "every", "on", "last", "note"}]}
        self.watch.setdefault("rules", [])
        self.slackin = saved(SLACKIN, {})                   # {"on", "every", "last", "checked", "note", "seen": [channel:ts], "servers", "day", "cost", "n"}
        self.slack_busy = False                             # a Slack check is running
        self.drafts = saved(DRAFTS, [])                     # [{"id", "sid", "agent", "for", "where", "text", "exact", "at", "state", "edited", "older"}]
        self.thread = [m for m in saved(THREAD, []) if MANAGE_ONLY or not str(m.get("agent", "")).startswith("zz ")]                     # [{"id", "at", "from", "kind", "text", "sid", "agent", "card", "state"}]
        self.thinking = False                               # the manager is working on something the user said
        self.mine = {}                                      # session id -> {"text": what the manager last sent it, "n": how many in a row}
        self.typing = ("", 0.0)                             # the agent the user is writing to in the app right now, and when that was seen
        self.based = {}                                     # session id -> the earlier answers shown to the model for its current reply, by their P-number
        self.kinds = {}                                     # kind of stop -> {"n": answers he gave in the Manager tab, "as_drafted": how many were the draft unchanged}
        try:
            for line in open(OUTCOMES):
                o = json.loads(line)
                if o.get("stop") == "report":           # a report he answered: it only counts for the guess score
                    continue
                k = self.kinds.setdefault(o.get("stop_kind") or "before kinds were tracked", {"n": 0, "as_drafted": 0})
                k["n"] += 1
                k["as_drafted"] += o.get("kind") == "as drafted"
        except (OSError, ValueError):
            pass
        self.reads = {"day": "", "n": 0, "cost": 0.0}       # the manager's own reading runs today, and what they cost (kept across restarts)
        try:
            kept = json.loads(READS.read_text())
            if kept.get("day") == time.strftime("%Y-%m-%d"):
                self.reads = {"day": kept["day"], "n": int(kept["n"]), "cost": float(kept["cost"])}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.score = {"n": 0, "as_drafted": 0}              # questions he answered in the Manager tab, and how many went out exactly as drafted
        self.guesses = []                                   # every answer of his that had a "what I think you'd say" beside it: {"at", "stop_kind", "guess_kind", "change"}
        try:
            for line in open(OUTCOMES):
                o = json.loads(line)
                if o.get("guess_kind"):
                    self.guesses.append({k: o.get(k) for k in ("at", "stop_kind", "guess_kind", "change")})
                if o.get("stop") == "report":
                    continue
                self.score["n"] += 1
                self.score["as_drafted"] += o.get("kind") == "as drafted"
        except (OSError, ValueError):
            pass
        self.focused_at = 0.0                               # last time the app's window was in front with him in it
        self.phone_lock = threading.Lock()                  # one phone alert at a time (starting its session takes a few seconds)
        self.cards = saved(CARDS, {})                       # session id -> {"key", "state", "did", "needs", "nothing", "look", "routine", "at"}
        self.handled = []                                   # what the manager sent by itself: {"at", "agent", "say", "order"}
        self.windows = saved(WINDOWS, [])                   # [{"id", "name", "folders": "names or paths, separated by commas"}]
        self.names = saved(NAMES, {})                       # session id -> {"name", "was", "at"}: names he gave agents here
        self.fresh = saved(FRESH, {})                       # session id -> a "start fresh" hand-over in progress or done
        self._health = (0.0, None)                          # (when, the last "is everything working?" answer)
        self.watching = ""                                  # the rule being checked right now
        self.aside_busy = set()    # agents with a side question in flight (one at a time each)
        try:                       # session id -> [{"id", "q", "a", "at"}]
            self.asides = {k: v for k, v in json.loads(ASIDES.read_text()).items() if isinstance(v, list)}
        except (OSError, ValueError, AttributeError):
            self.asides = {}
        self.tally = spend.Tally()  # what every conversation on this Mac has spent (read in the background by spend_loop)
        self.spend_view = None      # what the page shows about spend; None until the first read is done
        self.spend_sid = {}         # session id -> dollars it and its helpers spent today
        self.heavy = {}            # pid -> workdir, change, PR, ready record, files, helpers
        self.past = []             # past conversations, newest first
        self._past_at = 0.0
        self._past_lock = threading.Lock()

    # -- cheap, refreshed on demand
    def rows(self):
        with self.lock:
            if time.time() - self._rows[0] > 1:
                self._rows = (time.time(), self.list_agents())
                self.seen_tmux.update(a["tmux"] for a in self._rows[1] if a["tmux"])
            return self._rows[1]

    # -- accounts: the plans agents run on, each with its engine and its own settings folder
    def accounts(self):
        """[{id, name, engine, home (expanded)}], the default first. Read again whenever accounts.json changes."""
        try:
            m = ACCOUNTS.stat().st_mtime
        except OSError:
            m = None
        if self._accts[0] != m or self._accts[1] is None:
            got = accounts.load(ACCOUNTS)
            for a in got["accounts"]:
                a["home"] = accounts.expand(a["home"])
            self._accts = (m, got)
        return self._accts[1]["accounts"]

    def account(self, aid=None):
        """An account by id; the default one when aid is empty or unknown."""
        accs = self.accounts()
        return next((a for a in accs if a["id"] == aid), accs[0])

    def account_of(self, sid):
        return self.account(self._sid_acct.get(sid))

    def manager_account(self):
        """The account the manager's own runs use (its reads, its replies, the phone session): always a Claude account."""
        self.accounts()
        a = self.account(self._accts[1]["manager"])
        return a if a["engine"] == "claude" else self.account()

    def engine(self, acc):
        return engines.get(acc.get("engine"))

    def can(self, a, feature):
        """Does the engine this agent runs on do this (see engines/README.md, FEATURES)?"""
        eng = engines.get(a.get("engine") or "claude")
        return bool(eng) and feature in eng.FEATURES

    def claude_env(self, acc=None):
        """Environment for a headless `claude` run of the manager's (its account's sign-in and folder)."""
        return engines.get("claude").env(acc or self.manager_account())

    def list_agents(self):
        """Every live agent on every account, waiting ones first. Scheduled, scripted runs (the Slack responder,
        daily jobs) start and finish on their own; they aren't agents to watch or answer, so the app leaves them out."""
        accs, out = self.accounts(), []
        many = len(accs) > 1
        for acc in accs:
            eng = self.engine(acc)
            if not eng:
                continue
            try:
                found = eng.sessions(acc)
            except Exception as e:      # one account's odd folder must not empty the whole list
                print(f"agents: {acc['name']}: {e!r}", flush=True)
                continue
            for a in found:
                if a.get("bot"):
                    continue
                a.update(account=acc["id"], plan=acc["name"] if many else "", engine=acc["engine"])
                if a.get("sid"):
                    self._sid_acct[a["sid"]] = acc["id"]
                    given = (self.names.get(a["sid"]) or {}).get("name")
                    if given:                   # a name he gave it in the app wins over the program's own, on every engine
                        a["title"] = given
                out.append(a)
        out += self.signin_rows(out, many)
        out.sort(key=lambda a: (a["group"] != "waiting", -a["age"]))
        return out

    def signin_rows(self, found, many):
        """Sign-in terminals whose agent program has not started a session yet (it is still showing its own
        sign-in screen), so they can be seen and typed into like any agent."""
        if not self.signins:
            return []
        out, now = [], time.time()
        for name, s in list(self.signins.items()):
            if any(a["tmux"] == name for a in found) or now - s["at"] > 3600:
                self.signins.pop(name, None)        # its session has started: signed in (or given up on); check again now
                threading.Thread(target=self.check_signins, args=(s["account"],), daemon=True).start()
                continue
            pane = self.v.tmux("list-panes", "-t", f"={name}:", "-F", "#{pane_pid}\t#{pane_dead}").partition("\n")[0]
            ppid, _, dead = pane.partition("\t")
            if not ppid.isdigit() or dead == "1":
                self.signins.pop(name, None)
                continue
            child = self.v.run(["pgrep", "-P", ppid]).split()
            acc = self.account(s["account"])
            out.append({"pid": int(child[0]) if child else int(ppid), "sid": "", "kind": "interactive", "title": s["title"], "group": "waiting",
                        "label": "waiting for you", "age": (now - s["at"]) * 1000, "cwd": str(self.v.WORKSHOP), "dev": "", "term": "",
                        "where": "this app", "tmux": name, "bg": False, "signin": True,
                        "account": acc["id"], "plan": acc["name"] if many else "", "engine": acc["engine"]})
        return out

    def start(self, acc, label, cwd, **how):
        """Start an agent under an account in a new terminal of this app. Returns why it died at once, or ""."""
        eng = self.engine(acc)
        if not eng:
            return f"This app has no “{acc.get('engine')}” engine installed."
        code = self.code_for(acc, how.pop("code", None), how.get("resume"))
        name = self.v.tmux_start(label, cwd, eng.start_command(acc, label, cwd, code=code, **how))
        self.mark_code(name, code)
        return self.started(self.track(name, label, acc))

    # -- Code Mode (Claude Code, experimental): chosen when an agent starts, never changed while it runs
    def code_for(self, acc, asked=None, resume=None):
        """Whether an agent starting now runs in Code Mode: what was picked for it, else (reopening one) what it ran
        in before, since a Code Mode conversation can only be reopened in Code Mode, else his default in Settings."""
        if (acc or {}).get("engine", "claude") != "claude":
            return False
        if asked is not None:
            return bool(asked)
        if resume:
            return resume in self.policy.get("code_sids", [])
        return bool(self.policy.get("code", False))

    def mark_code(self, name, code):
        if name and code:
            self.policy["code_tmux"] = (self.policy.get("code_tmux", []) + [name])[-200:]
            self.keep(POLICY, self.policy)

    def in_code(self, a):
        """Is this agent in Code Mode? Learnt from its terminal the first time it is seen, then kept by its conversation."""
        sids = self.policy.get("code_sids", [])
        if a.get("sid") and a["sid"] in sids:
            return True
        if a.get("tmux") and a["tmux"] in self.policy.get("code_tmux", []):
            if a.get("sid"):
                self.policy["code_sids"] = (sids + [a["sid"]])[-400:]
                self.keep(POLICY, self.policy)
            return True
        return False

    def track(self, name, title, acc, signing=False):
        """An agent started on an account that is not signed in shows its program's sign-in screen and has no
        session yet: list its terminal anyway (see signin_rows), so it can be seen and typed into."""
        if name and (signing or (self.signin.get(acc["id"]) or {}).get("in") is False):
            self.signins[name] = {"title": title, "account": acc["id"], "at": time.time()}
        return name

    def focused(self):
        return self.ghostty.focus if self.ghostty else ""

    def transcript_path(self, sid):
        path = self._tpath.get(sid)
        if path is not None and not os.path.exists(path):     # gone: Gemini starts a new file when it restarts itself
            path = self._tpath.pop(sid, None) and None
        if path is None and sid:
            acc = self.account_of(sid)
            eng = self.engine(acc)
            path = eng.transcript_path(acc, sid) if eng else None
            if path:
                self._tpath[sid] = path
        return path

    def transcript_mtime(self, sid):
        path = self.transcript_path(sid)
        try:
            return os.path.getmtime(path) if path else 0
        except OSError:
            return 0

    def scan(self, sid):
        """Fold what has been added to an agent's conversation since last time into what we know: the
        conversation, the files and links it produced, what it is doing right now. How a conversation
        file is read is the engine's (engines/<name>.py, read())."""
        with self.lock:
            st = self._scan.get(sid)
            if st is None:
                st = new_scan()
                if not sid:
                    return st
                self._scan[sid] = st
            eng = self.engine(self.account_of(sid))
            if eng:
                eng.read(self.transcript_path(sid), st)
            return st

    def status(self, sid):
        """What the session's own status line last reported: cost, share of memory used, model."""
        path = STATUS / f"{sid}.json"
        try:
            m = os.path.getmtime(path)
        except OSError:
            return {}
        old = self._status.get(sid)
        if old and old[0] == m:
            return old[1]
        try:
            s = json.loads(path.read_text())
        except (OSError, ValueError):
            return old[1] if old else {}
        cw = s.get("context_window") or {}
        out = {"cost": (s.get("cost") or {}).get("total_cost_usd"), "ctx_pct": cw.get("used_percentage"),
               "ctx_size": cw.get("context_window_size"), "model": (s.get("model") or {}).get("display_name") or "",
               "effort": (s.get("effort") or {}).get("level") or "", "at": m}
        self._status[sid] = (m, out)
        return out

    def vitals(self, a):
        st, su = self.scan(a["sid"]), self.status(a["sid"])
        return {"cost": su.get("cost"), "ctx_pct": su.get("ctx_pct"), "ctx_tokens": st["ctx"],
                "model": su.get("model") or (engines.get(a.get("engine")) or engines.get("claude")).model_label(st["model"]), "effort": su.get("effort") or st["effort"],
                "steps": st["steps"], "prompts": st["prompts"]}

    def pulse(self, st, minutes=60, slots=30):
        now, per = int(time.time() // 60), minutes // slots
        out = [0] * slots
        for m, n in list(st["pulse"].items()):      # a copy: another thread may be adding this minute
            i = slots - 1 - (now - m) // per
            if 0 <= i < slots:
                out[i] += n
        return out

    def workdir(self, a, wrote):
        """The code repo an agent is working in: where it last wrote a file, else where it started.
        "" when that is the shared workshop, which has no single change to describe."""
        for d in [os.path.dirname(fp) for fp in wrote[:3]] + [a["cwd"]]:
            root = self.v.git_root(d)
            if root and Path(root) != self.v.WORKSHOP:
                return root
        return ""

    # -- helpers an agent started (its subagents)
    def team(self, sid):
        path = self.transcript_path(sid)
        if not path:
            return {"running": [], "recent": [], "total": 0, "done": 0}
        eng = self.engine(self.account_of(sid))
        return eng.helpers(path) if eng else {"running": [], "recent": [], "total": 0, "done": 0}

    # -- heavier, refreshed in the background while a page is open
    def refresh(self, a):
        v, old = self.v, self.heavy.get(a["pid"], {})
        mtime = self.transcript_mtime(a["sid"])
        if old.get("mtime") == mtime and "files" in old:     # transcript unchanged: same files, same repo
            wd, files = old["workdir"], old["files"]
        else:
            st = self.scan(a["sid"])
            wrote = list(reversed(st["files"]))[:40]
            wd = self.workdir(a, wrote)
            shown = wrote + [fp for fp in reversed(st["seen"]) if fp not in wrote][:60]
            files = [{"path": fp, "name": os.path.basename(fp), "dir": self.folder_label(fp, wd or a["cwd"])}
                     for fp in shown]
        for f in files:
            try:
                st = os.stat(f["path"])
                f.update(age=(time.time() - st.st_mtime) * 1000, size=st.st_size, stamp=int(st.st_mtime * 1000),
                         kind="secret" if SECRET.search(f["path"]) else kind_of(f["path"]))
            except OSError:
                f.update(age=None, size=None, stamp=0, kind="gone")
        new = {"mtime": mtime, "workdir": wd, "files": files, "at": time.time(), "team": self.team(a["sid"])}
        if wd:
            new.update(change=v.shape_data(wd), pr=v.pr_data(wd), ready=v.ready_record(wd))
        self.heavy[a["pid"]] = new
        return new

    def sweep(self):
        """Close terminals whose agent has quit. A terminal stays open on its last screen when its agent
        ends with an error (being told to quit counts), and nothing in the app would ever show it again."""
        v = self.v
        for line in v.tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_dead}").splitlines():
            name, _, dead = line.partition("\t")
            if dead != "1":
                continue
            # An agent that never showed up died while starting: keep what its terminal said, so the page can say why.
            if name not in self.seen_tmux:
                shown = [l.strip() for l in v.tmux("capture-pane", "-p", "-t", f"={name}:").splitlines() if l.strip()]
                title = next((m.group(1) for m in (re.search(r"claude -n '([^']+)'", l) for l in shown) if m), name)
                words = [l for l in shown if not l.startswith("Pane is dead") and "; exit" not in l
                         and not l.startswith(("shell-init:", "job-working-directory:"))]
                with self.lock:
                    if not any(f["name"] == name for f in self.failed):
                        self.failed.append({"name": name, "title": title, "at": time.time(), "told": False,
                                            "text": " ".join(words[-2:])[:400] or "It stopped as soon as it started."})
                    self.failed = [f for f in self.failed if time.time() - f["at"] < 900][-20:]
                print(f"start failed: {title!r}: {' '.join(words[-2:])[:200]}", flush=True)
            v.tmux("kill-session", "-t", f"={name}")

    def started(self, name, wait=3.0):
        """Why a terminal that was just started has already died ("" if it is still up after a few seconds).
        A start that fails later than that is reported to the page through the list of failed starts."""
        if not name:
            return "Its terminal couldn't be opened."
        self.seen_tmux.discard(name)        # a name can be used again; this start has not shown up yet
        end = time.time() + wait
        while True:
            hit = next((f for f in self.failed if f["name"] == name), None)
            if hit:
                hit["told"] = True
                return hit["text"]
            state = self.v.tmux("display-message", "-p", "-t", f"={name}:", "#{pane_dead}")
            if state == "1":
                self.sweep()
                continue
            if state != "0":
                return "It closed as soon as it started."
            if time.time() >= end:
                return ""
            time.sleep(0.4)

    def folder_label(self, path, base):
        d = os.path.dirname(path)
        if base and (d == base or d.startswith(base.rstrip("/") + "/")):
            rel = os.path.relpath(d, base)
            return "" if rel == "." else rel
        return self.v.tidy(d, "", 60)

    def worker(self):
        last = history = 0.0
        while True:
            looking = time.time() - self.seen < 30
            if looking or (self.pages and time.time() - last > 60):
                last = time.time()
                live = set()
                for a in self.rows():
                    live.add(a["pid"])
                    try:
                        self.refresh(a)
                    except Exception as e:      # one odd repo must not stop the page
                        print(f"refresh {a['pid']}: {e!r}", flush=True)
                for pid in set(self.heavy) - live:
                    del self.heavy[pid]
                self.sweep()
            if time.time() - history > (120 if self.pages else 900):
                history = time.time()
                try:
                    self.index_past()
                except Exception as e:
                    print(f"history: {e!r}", flush=True)
            time.sleep(5)

    # -- past conversations, so any of them can be found and reopened
    def index_past(self, fresh=0):
        """Re-read the list of past conversations (only files that changed are opened again)."""
        if time.time() - self._past_at < fresh or not self._past_lock.acquire(blocking=False):
            return
        try:
            self._index_past()
            self._past_at = time.time()
        finally:
            self._past_lock.release()

    def _index_past(self):
        out, many = [], len(self.accounts()) > 1
        for acc in self.accounts():
            eng = self.engine(acc)
            if not eng:
                continue
            try:
                found = eng.history(acc)
            except Exception as e:
                print(f"history: {acc['name']}: {e!r}", flush=True)
                continue
            for e in found:
                e.update(account=acc["id"], plan=acc["name"] if many else "")
                self._sid_acct.setdefault(e["sid"], acc["id"])
                out.append(e)
        out.sort(key=lambda e: -e["last"])
        self.past = out

    def history(self, query, limit=80):
        self.index_past(fresh=15)
        words = [w for w in query.lower().split() if w]
        rows = self.rows()
        live, names = {a["sid"]: a["pid"] for a in rows}, {a["sid"]: a["title"] for a in rows}
        out, hidden, n_hidden = [], [], 0
        for e in self.past:
            given = (self.names.get(e["sid"]) or {}).get("name", "")
            if words and not all(w in e["hay"] or w in given.lower() for w in words):
                continue
            # The name he gave it, then the name it runs under, then its own name, then what it was asked: always clean.
            title = names.get(e["sid"]) or self.past_title(e)
            why = "test" if is_test(title, e["cwd"]) or is_test(e.get("name"), "") else \
                  "helper" if title in HELPER_TITLES + (PHONE_TITLE,) or title.startswith("Sign in: ") or e["first"].startswith((PHONE_BRIEF[:60], DEFAULT_BRIEF[:60])) else ""
            if why:
                n_hidden += 1
                if len(hidden) >= 40:
                    continue
            elif len(out) >= limit:
                continue
            su = self.status(e["sid"]) if e["sid"] in live else {}
            (hidden if why else out).append({
                "sid": e["sid"], "title": title, "place": e["place"],
                "first": clean_line(e["first"]), "last_prompt": clean_line(e["last_prompt"]), "cost": su.get("cost") or e["cost"],
                "last": e["last"], "live": live.get(e["sid"], 0), "via": "VS Code" if "vscode" in e["via"] else "Terminal",
                "big": e["size"] > 20_000_000, "there": os.path.isdir(e["cwd"]), "plan": e.get("plan", ""), "hidden": why})
        return {"total": len(self.past), "shown": out, "hidden": hidden, "n_hidden": n_hidden}

    def past_title(self, e):
        """The name he gave it, then its own name, then what it was asked: always clean."""
        return (self.names.get(e["sid"]) or {}).get("name") or e.get("name") or clean_title(e["title"]) or clean_title(e["first"], 70) or "Untitled"

    # -- instructions lined up for an agent: each goes out when the agent finishes what it is doing
    def save_queues(self):
        try:
            tmp = QUEUE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.queues))
            os.replace(tmp, QUEUE)
        except OSError as e:
            print(f"queue: could not save: {e!r}", flush=True)

    def mode_of(self, sid):
        return self.qmode.get(sid, self.qdefault)

    def save_modes(self):
        try:
            QMODES.write_text(json.dumps({"default": self.qdefault, "agents": dict(list(self.qmode.items())[-200:])}))
        except OSError as e:
            print(f"queue: could not save how messages go out: {e!r}", flush=True)

    def remember(self, what, a, items):
        """Write lined-up messages, in full, to the history file with what just happened to them."""
        try:
            with open(QLOG, "a") as f:
                for i in items:
                    f.write(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), "what": what, "agent": a.get("title", ""), "sid": a.get("sid", ""),
                                        "text": i.get("text", ""), "files": i.get("files") or []}) + "\n")
        except OSError as e:
            print(f"queue: could not write the history: {e!r}", flush=True)

    def arrived(self, sid, size, wait=8.0):
        """Did a message typed into an idle agent reach its conversation? Its conversation file grows the
        moment it takes a prompt; if nothing is written for a few seconds, the message did not go in."""
        path = self.transcript_path(sid)
        if not path or size is None:
            return True                 # nothing to check against: assume it went, as before
        end = time.time() + wait
        while time.time() < end:
            try:
                if os.path.getsize(path) > size:
                    return True
            except OSError:
                return True
            time.sleep(0.4)
        return False

    def size_now(self, a, text=""):
        """The size of an idle agent's conversation file, to check a message against; None while it is working
        (a message sent then is only recorded when the agent gets to it), and for a slash command (many of
        those open a picker or change a setting without adding to the conversation)."""
        if a["group"] == "working" or text.lstrip().startswith("/"):
            return None
        try:
            return os.path.getsize(self.transcript_path(a["sid"]) or "")
        except OSError:
            return None

    def deliver(self, a, everything=None, again=False):
        """Send what is lined up for an agent: the next message, or all of it as one message (by default,
        whichever that agent is set to). True if it went, False if its terminal couldn't be typed into,
        None if nothing is lined up, "held" if it was typed in but never showed up in the conversation
        (it is then kept, and not sent again until asked: again=True)."""
        sid = a["sid"]
        with self.qlock:
            items = self.queues.get(sid) or []
            if not items:
                return None
            if again:
                for i in items:
                    i.pop("held", None)
            elif items[0].get("held"):
                return "held"
            if everything is None:
                everything = self.mode_of(sid) == "all"
            batch = list(items) if everything else items[:1]
            text = "\n\n".join(i["text"] for i in batch if i.get("text"))
            files = [f for i in batch for f in (i.get("files") or [])]
            size = self.size_now(a, text)
            if not self.type_into(a, text, self.attached(files)):
                return False
            if not self.arrived(sid, size):
                for i in batch:
                    i["held"] = True
                self.save_queues()
                self.qnote[sid] = HELD
                self.remember("typed in but did not arrive; kept", a, batch)
                print(f"queue: {len(batch)} for {a['title']!r} did not arrive; kept: {text[:80]!r}", flush=True)
                return "held"
            self.remember("sent", a, batch)
            gone = {i.get("id") for i in batch}
            left = [i for i in self.queues.get(sid, []) if i.get("id") not in gone]
            if left:
                self.queues[sid] = left
            else:
                self.queues.pop(sid, None)
            self.save_queues()
        self.qsent[sid] = {"at": time.time(), "busy": False}
        self._rows = (0.0, [])
        print(f"queue: sent {len(batch)} to {a['title']!r}: {text[:80]!r}", flush=True)
        return True

    def attached(self, paths):
        """The files among paths that really are attachments made through the app, in order."""
        out = []
        for p in paths if isinstance(paths, list) else []:
            p = os.path.realpath(str(p))
            if p.startswith(str(ATTACH) + "/") and os.path.isfile(p) and p not in out:
                out.append(p)
        return out[:20]

    def tmux_paste(self, name, text):
        v = self.v
        try:
            buf = "vibe-send-" + secrets.token_hex(4)      # its own buffer: two sends at once must not swap messages
            subprocess.run(v.TMUX + ["load-buffer", "-b", buf, "-"], input=text, text=True, capture_output=True,
                           timeout=10, env=v.clean_env(), check=True)
            subprocess.run(v.TMUX + ["paste-buffer", "-p", "-d", "-b", buf, "-t", f"={name}:"], capture_output=True,
                           timeout=10, env=v.clean_env(), check=True)
        except (OSError, subprocess.SubprocessError):
            return False
        return True

    def prompt_box(self, name, engine="claude"):
        """What is in an agent's prompt box right now, or None if no prompt box is on screen (how a prompt box
        looks is its engine's: engines/<name>.py, prompt_box())."""
        eng = engines.get(engine)
        return eng.prompt_box(self.v.tmux("capture-pane", "-p", "-t", f"={name}:").splitlines()) if eng else None

    def tmux_say(self, name, text, engine="claude"):
        """Paste text into an agent's prompt and make sure it arrived: now and then a paste doesn't land, and
        pressing Enter on an empty prompt would lose the message without a word. True once it is there."""
        before = self.prompt_box(name, engine)
        for attempt in range(3):
            if not self.tmux_paste(name, text):
                return False
            time.sleep(0.35 + 0.3 * attempt)
            if before is None or self.prompt_box(name, engine) != before:
                return True
            print(f"send: a paste into {name!r} didn't land; trying again", flush=True)
        return False

    # -- side questions (/btw): Claude answers in a panel at the foot of its terminal and keeps working.
    # Nothing of it is written to the conversation, so the answer is read off the screen and kept here.
    def side_panel(self, name):
        """The side-question panel on an agent's screen, as (question, answer, finished), or None if it is closed."""
        lines = self.v.tmux("capture-pane", "-p", "-J", "-t", f"={name}:").splitlines()
        foot = next((i for i in range(len(lines) - 1, -1, -1) if "Esc to close" in lines[i]), -1)
        asked = next((i for i in range(foot - 1, -1, -1) if lines[i].startswith("  /btw ")), -1) if foot > 0 else -1
        if asked < 0:
            return None
        answer = "\n".join(l[4:] if l.startswith("    ") else l.strip() for l in lines[asked + 1:foot]).strip()
        waiting = not answer or "Answering…" in answer
        return lines[asked][7:].strip(), "" if waiting else answer, (not waiting) and "to copy" in lines[foot]

    def aside(self, a, question):
        name, sid = a["tmux"], a["sid"]
        if sid in self.aside_busy:
            return {"error": "It is still answering your last side question."}
        self.aside_busy.add(sid)
        try:
            if self.side_panel(name):                   # one left open from before
                self.v.tmux("send-keys", "-t", f"={name}:", "Escape")
                time.sleep(0.4)
            if not self.tmux_say(name, "/btw " + " ".join(question.split())):
                return {"error": "Couldn't type into that terminal just now."}
            time.sleep(0.3)
            self.v.tmux("send-keys", "-t", f"={name}:", "Enter")
            end, got, last, steady = time.time() + 90, "", "", 0
            while time.time() < end:
                time.sleep(0.5)
                panel = self.side_panel(name)
                if not panel:
                    continue
                _, answer, finished = panel
                steady = steady + 1 if answer and answer == last else 0
                last = answer
                if answer and (finished or steady >= 6):
                    got = answer
                    break
            for _ in range(3):                          # put its terminal back as it was
                self.v.tmux("send-keys", "-t", f"={name}:", "Escape")
                time.sleep(0.4)
                if not self.side_panel(name):
                    break
            if not got:
                return {"error": "It didn't answer within a minute and a half." if not last else "The answer didn't finish in time; look at its terminal."}
            with self.qlock:
                kept = self.asides.setdefault(sid, [])
                kept.append({"id": int(time.time() * 1000), "q": question, "a": got, "at": time.time()})
                del kept[:-20]
                try:
                    ASIDES.write_text(json.dumps(self.asides))
                except OSError:
                    pass
            self.remember("asked on the side", a, [{"text": question + "\n-> " + got, "files": []}])
            return {"ok": "", "answer": got}
        finally:
            self.aside_busy.discard(sid)

    def commands(self):
        try:
            return json.loads(COMMANDS.read_text())
        except (OSError, ValueError):
            return {"learned": "", "commands": []}

    def type_into(self, a, text, files=()):
        """Give an agent a message, with any pictures and files, and press Enter. True if it went.
        A picture goes in the way dragging it onto the terminal does: its path pasted on its own, which
        Claude turns into an attached image. Other files are named in the message for it to open."""
        v = self.v
        pictures = [f for f in files if f.lower().endswith(PICTURES)]
        others = [f for f in files if f not in pictures]
        if others:
            text = (text + "\n\n" if text else "") + "Attached files (open them):\n" + "\n".join(others)
        if a["tmux"]:
            for path in pictures:
                if not self.tmux_say(a["tmux"], path, a.get("engine") or "claude"):
                    return False
                time.sleep(0.8)
            if text and not self.tmux_say(a["tmux"], text, a.get("engine") or "claude"):
                return False
            time.sleep(0.3)
            v.tmux("send-keys", "-t", f"={a['tmux']}:", "Enter")
            return True
        if a["term"]:
            if pictures:
                text = (text + "\n\n" if text else "") + "Attached pictures (look at them):\n" + "\n".join(pictures)
            return v.osa(GHOSTTY_TYPE, a["term"], str(a["pid"]), text) == "ok"
        return False

    def queue_step(self):
        if not self.queues:
            return
        now = time.time()
        for a in self.rows():
            sid = a["sid"]
            if not self.queues.get(sid):
                continue
            sent = self.qsent.setdefault(sid, {"at": 0.0, "busy": True})
            if self.queues[sid][0].get("held"):         # it did not arrive last time: wait to be told to try again
                self.qnote[sid] = HELD
                continue
            if a["group"] == "working":
                sent["busy"] = True
                self.qnote[sid] = ""
                continue
            if not (a["tmux"] or a["term"]):
                self.qnote[sid] = f"This agent runs in {a['where']}, so these can't be sent from here."
                continue
            if a["label"] != "waiting for you":         # some other state than plainly idle: don't type into it
                self.qnote[sid] = "It is showing a prompt of its own. Answer it in the terminal and the queue carries on."
                continue
            if self.scan(sid)["now"] == "Asking you a question" or self.picker(a):       # never type a message into a choice it is showing
                self.qnote[sid] = "It is asking you a question. Answer it and the queue carries on."
                continue
            self.qnote[sid] = ""
            # Idle for a few seconds, and it has either worked since the last one went out or that was a while ago.
            # (its state changing after the last one went out also counts as having worked: a quick reply can fall between two looks)
            moved = now - a["age"] / 1000 > sent["at"] + 0.5
            if a["age"] < 3000 or not (sent["busy"] or moved or now - sent["at"] > 45):
                continue
            if self.deliver(a) is False:
                self.qnote[sid] = "Couldn't type into its terminal just now; trying again."

    # -- the manager session, its suggestions, and the watch that feeds it
    @staticmethod
    def keep(path, data):
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            if path == POLICY:          # it can hold his Slack webhook address: readable by him only
                os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except OSError as e:
            print(f"could not save {path.name}: {e!r}", flush=True)

    def find_agent(self, ref):
        """An agent by its number, or by any part of its name if that picks out exactly one."""
        rows = self.rows()
        if isinstance(ref, int) or str(ref).isdigit():
            return next((a for a in rows if a["pid"] == int(ref)), None)
        want = str(ref or "").strip().lower()
        hits = [a for a in rows if want and want in a["title"].lower()]
        exact = [a for a in hits if a["title"].lower() == want]
        return exact[0] if len(exact) == 1 else hits[0] if len(hits) == 1 else None

    def file_idea(self, a, text, why="", source="", who="manager"):
        with self.qlock:
            self.ideas.append({"id": int(time.time() * 1000) + len(self.ideas) % 997, "sid": a["sid"], "agent": a["title"], "text": text[:8000],
                               "why": why[:600], "source": source[:400], "from": who, "at": time.time()})
            del self.ideas[:-200]
            self.keep(IDEAS, self.ideas)
        self.remember("suggested by the " + who, a, [{"text": text, "files": []}])
        return {"ok": f"Filed as a suggestion for “{a['title']}”. It waits for the user's yes in the app; it has NOT been sent."}

    def watch_prompt(self, rule, since):
        agents = "\n".join(f"- {a['title']} (in {self.v.place(a['cwd'])}; {a['label']})" for a in self.rows() if a["title"] != "Manager") or "- (none running)"
        return f"""You are the watch for the user's Agents app: a short, read-only check. Rule: "{rule.get('name') or 'unnamed'}".

Look for anything NEW since {time.strftime('%Y-%m-%d %H:%M', time.localtime(since))} (local time) in:
- Slack: {rule.get('slack') or '(nothing)'} (use the Slack tools; read only)
- Meetings: {rule.get('meetings') or '(nothing)'} (use the Granola and Zoom tools: notes, summaries, action items of meetings whose title, people or topics match)

Agents running now:
{agents}
{('Only these agents are in scope: ' + rule['agents']) if rule.get('agents') else ''}

For each concrete decision, request or update that changes what one of those agents should do next, file ONE suggestion:

  {CTL} suggest "<agent name>" --why "<who said what, in one sentence, quoting it>" --source "<meeting title and date, or Slack channel and link>" "<the message to give that agent, written the way the user would instruct it>"

Rules: only what a source actually says, and say who said it; nothing from your own ideas; do not repeat something already in `{CTL} inbox`; do not post, send or change anything anywhere. If nothing new is relevant, file nothing. End with ONE line: what you checked and how many suggestions you filed."""

    def watch_run(self, rule):
        """Check one watch rule now: a short headless Claude run that reads Slack and meeting notes and files suggestions."""
        if self.watching:
            return
        self.watching = rule.get("id") or "?"
        started = time.time()
        since = rule.get("last") or started - 24 * 3600
        try:
            p = subprocess.run([CLAUDE_BIN, "-p", self.watch_prompt(rule, since), "--model", MODELS["read"]],
                               capture_output=True, text=True, timeout=600, cwd=str(self.v.WORKSHOP), stdin=subprocess.DEVNULL,
                               env=dict(self.v.clean_env(), VIBE_BY="watch", VIBE_KEY=str(KEY), PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", **self.claude_env()))
            said = (p.stdout or p.stderr or "").strip()
            note = next((l.strip() for l in said.splitlines() if l.strip()), "It said nothing.")[:300]
            ok = p.returncode == 0
        except subprocess.TimeoutExpired:
            said, note, ok = "", "The check took over ten minutes and was stopped.", False
        except OSError as e:
            said, note, ok = "", f"The check could not start: {e}", False
        with self.qlock:
            if ok:
                rule["last"] = started
            rule["note"], rule["checked"] = note, time.time()
            self.keep(WATCH, self.watch)
        try:
            with open(WATCHLOG, "a") as f:
                f.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} rule {rule.get('name')!r} ({time.time() - started:.0f}s, {'ok' if ok else 'failed'})\n{said[-4000:]}\n")
        except OSError:
            pass
        print(f"watch: {rule.get('name')!r}: {note}", flush=True)
        self.watching = ""

    # -- after the Mac restarts (or crashes), the agents that were open come back on their own
    def remember_loop(self):
        """Every half minute, note which agents are open. When the server starts and their terminals are gone
        (the Mac restarted or crashed since that note), reopen each conversation where it left off."""
        time.sleep(15)
        try:
            self.reopen_after_restart()
        except Exception as e:
            print(f"reopen: {e!r}", flush=True)
        while True:
            try:
                self.remember_open()
            except Exception as e:
                print(f"remember: {e!r}", flush=True)
            time.sleep(30)

    def worth_reopening(self):
        return [a for a in self.rows() if a.get("sid") and (a.get("tmux") or a.get("term")) and not a.get("signin")
                and a["title"] not in HELPER_TITLES + (PHONE_TITLE,)]

    def remember_open(self):
        self.keep(OPEN_AGENTS, {"at": time.time(), "agents": [{"sid": a["sid"], "title": a["title"]} for a in self.worth_reopening()]})

    def terminals_since(self):
        """When the app's terminals (tmux) started, or 0 if none is running: they all go when the Mac restarts."""
        got = self.v.tmux("display-message", "-p", "#{start_time}").strip()
        return int(got) if got.isdigit() else 0

    def reopen_after_restart(self):
        try:
            saved = json.loads(OPEN_AGENTS.read_text())
        except (OSError, ValueError):
            return
        at, want = float(saved.get("at") or 0), saved.get("agents") or []
        since = self.terminals_since()
        if not want or (since and since <= at) or time.time() - at > 4 * 86400:
            return          # the terminals they ran in are still the same ones (nothing was lost), or the note is too old
        open_now = {a["sid"] for a in self.rows()}
        back, lost = [], []
        for x in want:
            if x.get("sid") in open_now:
                continue
            got = self.act("resume", {"sid": x["sid"]})
            (back if "ok" in got else lost).append(x.get("title") or "an agent")
            time.sleep(3)
        if back or lost:
            text = f"Your Mac restarted, so I reopened {len(back)} agent{'s' if len(back) != 1 else ''} that {'was' if len(back) == 1 else 'were'} open: " + ", ".join(back) + "." if back else ""
            if lost:
                text += (" " if text else "") + "These could not be reopened (find them in History): " + ", ".join(lost) + "."
            self.tell("note", text)
            print("reopen: " + text, flush=True)

    def watch_loop(self):
        while True:
            time.sleep(60)
            try:
                if not 7 <= time.localtime().tm_hour < 20:      # working hours only: every check costs something
                    continue
                for rule in list(self.watch.get("rules", [])):
                    every = max(5, int(rule.get("every") or 15)) * 60
                    if rule.get("on") and (rule.get("slack") or rule.get("meetings")) and time.time() - (rule.get("checked") or 0) >= every:
                        self.watch_run(rule)
            except Exception as e:
                print(f"watch: {e!r}", flush=True)

    # -- Slack messages for him, brought into the thread; drafts agents wrote for other people (the parsing is in inbox.py)
    def slack_me(self):
        """His Slack user id, read each time from manager.json (never kept anywhere else)."""
        try:
            return str(json.loads(SLACK_ME.read_text()).get("slack_id") or "").strip()
        except (OSError, ValueError, AttributeError):
            return ""

    def slack_due(self):
        s, t = self.slackin, time.localtime()
        if not s.get("on") or self.slack_busy or t.tm_wday >= 5 or not 7 <= t.tm_hour < 19:      # weekdays, 7am to 7pm: every check costs something
            return False
        return time.time() - (s.get("checked") or 0) >= max(5, int(s.get("every") or 15)) * 60

    def slack_loop(self):
        while SLACK_LOOP:
            time.sleep(30)
            try:
                if self.slack_due():
                    self.slack_check()
            except Exception as e:
                print(f"slack: {e!r}", flush=True)

    def slack_learn(self, r):
        """After a run: anything it had besides the Slack read tools is left out of the next one; a tool it tried that is not a
        Slack read is logged (it was refused: only reads are allowed and nothing is asked)."""
        extra = {t.split("__")[1] for t in r.get("tools") or [] if t.startswith("mcp__") and not t.startswith(inbox.SLACK)}
        if extra - set(self.slackin.get("servers") or []):
            self.slackin["servers"] = sorted(set(self.slackin.get("servers") or []) | extra)
        if r.get("strays"):
            print(f"slack: the check tried tools it may not use (refused): {r['strays']}", flush=True)

    def slack_check(self):
        """One check: new DMs to him and mentions of him since the last check, each posted in the thread as a card."""
        if self.slack_busy:
            return
        self.slack_busy = True
        s, started, cost, n, fresh, note = self.slackin, time.time(), 0.0, 0, [], ""
        try:
            me = self.slack_me()
            if not me:
                note = "Your Slack user id is not set in the manager's settings, so I can't tell which messages are for you."
            else:
                env = dict(self.v.clean_env(), PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", **self.claude_env())
                cwd = str(BRAIN if BRAIN.is_dir() else HOME)
                if not s.get("servers") or time.time() - (s.get("servers_at") or 0) > 6 * 3600:      # which connectors to leave out (no model run)
                    names = inbox.servers(CLAUDE_BIN, env, cwd)
                    if names:
                        s["servers"], s["servers_at"] = sorted(set(names) | set(s.get("servers") or [])), time.time()
                since = max(inbox.SINCE_FLOOR, (s.get("last") or started - inbox.FIRST_LOOK) - inbox.OVERLAP)
                r = inbox.run(CLAUDE_BIN, SLACK_MODEL, inbox.search_prompt(me, since), s.get("servers") or [], env, cwd)
                cost, n = cost + r["cost"], n + 1
                self.slack_learn(r)
                if r["error"] or not r["slack"]:
                    note = "Slack could not be reached on the last check: " + (r["error"] or "its connector did not answer.")
                else:
                    seen, found = set(s.get("seen") or []), {}
                    for name, inp, text, err in r["calls"]:
                        if name.endswith("slack_search_public_and_private") and not err:
                            for m in inbox.results(text):
                                found.setdefault(m["key"], m)
                    fresh = [m for m in sorted(found.values(), key=lambda m: m["at"]) if m["key"] not in seen and not inbox.keep_out(m, me)][:25]
                    if fresh:       # read each one again by its channel and time (and the message a thread reply answers)
                        prompt, calls = inbox.fetch_prompt(fresh)
                        r2 = inbox.run(CLAUDE_BIN, SLACK_MODEL, prompt, s.get("servers") or [], env, cwd)
                        cost, n = cost + r2["cost"], n + 1
                        self.slack_learn(r2)
                        again = {(inp.get("channel_id"), inp.get("oldest")): (text, err) for name, inp, text, err in r2["calls"]}
                        for m, (tool, c) in zip(fresh, calls):
                            text, err = again.get((c["channel_id"], c["oldest"]), ("", True))
                            ok = bool(text) and not err
                            m["checked"] = ("same" if inbox.flat(m["raw"]) in inbox.flat(inbox.payload(text)) else "differs") if ok else "once"
                            if m["thread_ts"] and ok:
                                m["parent_who"], m["parent_raw"] = inbox.parent_of(text)
                    s["last"] = started
                    s["seen"] = (list(s.get("seen") or []) + [m["key"] for m in fresh])[-3000:]
                    note = f"{many_words(len(fresh), 'new message')} for you." if fresh else "Nothing new for you."
            if fresh:
                picks = {}
                try:
                    picks = self.slack_suggest(fresh)
                except Exception as e:      # a suggestion is extra: the message still comes in
                    print(f"slack: suggestion failed: {e!r}", flush=True)
                for m in fresh:
                    a, why = picks.get(m["key"], (None, ""))
                    parent = {"who": m.get("parent_who") or "", "text": inbox.readable(m["parent_raw"])} if m.get("parent_raw") else None
                    self.tell("slack", f"{m['sender']} wrote to you in {m['where']}" + (" (a reply in a thread)" if m["thread_ts"] else "") + ".", state="open",
                              slack={"key": m["key"], "who": m["sender"], "where": m["where"], "dm": m["kind"] == "dm", "at": m["at"], "link": m["link"],
                                     "text": inbox.readable(m["raw"]), "parent": parent, "thread": bool(m["thread_ts"]), "checked": m.get("checked", "once")},
                              suggest={"sid": a["sid"], "agent": a["title"], "why": why} if a else None)
        finally:
            day = time.strftime("%Y-%m-%d")
            if s.get("day") != day:
                s["day"], s["cost"], s["n"] = day, 0.0, 0
            s["cost"], s["n"] = round(float(s.get("cost") or 0) + cost, 4), int(s.get("n") or 0) + n
            s["checked"], s["note"] = time.time(), note
            self.keep(SLACKIN, s)
            self.slack_busy = False
            print(f"slack: {note} ({cost:.4f} USD)", flush=True)

    def slack_targets(self):
        """The agents a Slack message can be sent to: every open one but the manager's own."""
        left = set(self.policy.get("left", []))
        return [a for a in self.rows() if a["title"] not in ("Manager", PHONE_TITLE) and not a.get("signin") and a["sid"] not in left
                and (a["title"].startswith(MANAGE_ONLY) if MANAGE_ONLY else True)]

    def slack_suggest(self, msgs):
        """Which open agent each message is most likely for: {key: (agent, why)}, only when it clearly fits. First by the
        project cards and plain word matches (no model); one short read for the messages that are still unclear."""
        agents = self.slack_targets()
        if not agents:
            return {}
        words = lambda t: {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{3,}", t or "")} - STOP - {"slack", "thanks", "thank", "please", "today", "know"}
        info = []
        for a in agents:
            st = self.scan(a["sid"])
            with self.lock:
                asked = st.get("asked") or ""
            try:
                proj = self.project_for(a, asked, "")
            except Exception:
                proj = None
            info.append((a, asked, proj, words(a["title"] + " " + asked[-1500:] + " " + os.path.basename(a.get("cwd") or ""))))
        out, unsure = {}, []
        for m in msgs:
            text = inbox.readable(m["raw"]) + "\n" + inbox.readable(m.get("parent_raw") or "")
            try:
                proj = self.project_for({"title": "", "cwd": ""}, "", text)
            except Exception:
                proj = None
            same = [x[0] for x in info if proj and x[2] and x[2][0] == proj[0]]
            if len(same) == 1:
                out[m["key"]] = (same[0], f"this looks like the {proj[1]} work")
                continue
            mine = words(text)
            ranked = sorted(((len(mine & x[3]), sorted(mine & x[3]), x[0]) for x in info), key=lambda r: -r[0])
            if ranked[0][0] >= 4 and (len(ranked) == 1 or ranked[0][0] >= 2 * ranked[1][0]):
                out[m["key"]] = (ranked[0][2], "it talks about " + ", ".join(ranked[0][1][:3]))
            else:
                unsure.append(m)
        if unsure:
            listing = "\n".join(f"{i + 1}. {a['title']} (folder {os.path.basename(a.get('cwd') or '') or '-'}; last asked: {' '.join(asked.split())[:240] or '-'})" for i, (a, asked, _, _) in enumerate(info))
            notes = "\n\n".join(f"Message {k + 1}, from {m['sender']} in {m['where']}:\n{inbox.readable(m['raw'])[:1500]}" for k, m in enumerate(unsure))
            got = self.read_run(f"""The user's open agents:
{listing}

Slack messages he just received:
{notes}

For each message, say which ONE agent's current work it is clearly about, or 0 if none clearly fits (a greeting, a new topic, or more than one could fit). Be strict: a wrong suggestion is worse than none.
Return ONLY JSON: {{"picks": [{{"message": 1, "agent": 0, "why": "this looks like the <few words> work"}}]}}""", model="haiku", timeout=120)
            try:
                for p in json.loads(got[got.index("{"):got.rindex("}") + 1]).get("picks") or []:
                    k, i = int(p.get("message") or 0) - 1, int(p.get("agent") or 0) - 1
                    if 0 <= k < len(unsure) and 0 <= i < len(info):
                        out[unsure[k]["key"]] = (info[i][0], str(p.get("why") or "")[:120])
            except (ValueError, TypeError, AttributeError):
                pass
        return out

    def slack_carry(self, line, m):
        """What an agent is sent about a Slack card: his line, then the message itself word for word (the app copies it)."""
        sl = m.get("slack") or {}
        block = f"From {sl.get('who')} in {sl.get('where')}, {time.strftime('%a %b %-d at %-I:%M %p', time.localtime(sl.get('at') or 0))}. Open it in Slack: {sl.get('link')}\n"
        if sl.get("parent"):
            block += f"It is a reply in a thread. The message it replies to, from {sl['parent'].get('who') or 'someone'}, word for word:\n<<<\n{sl['parent'].get('text')}\n>>>\n"
        block += f"The message, word for word:\n<<<\n{sl.get('text')}\n>>>"
        out = f"{(line or SLACK_LINE).strip()}\n\n{SLACK_HEAD}\n{block}"
        if len(out) > CARRY_MAX:
            try:
                SAID.mkdir(parents=True, exist_ok=True)
                path = SAID / f"slack-{m['id']}.txt"
                path.write_text(f"{SLACK_HEAD}\n{block}\n")
                out = f"{(line or SLACK_LINE).strip()}\n\n{SLACK_HEAD} It is long, so it is in this file: read every line of it before you act.\n{path}"
            except OSError:
                pass
        return out

    def drafts_from(self, a, reply, found):
        """Drafts the reading run found in an agent's reply, cut out of the reply word for word. A newer draft from the same
        agent for the same person takes the older one's place; the older one stays one click away.
        Off since 12/4: he asked for the drafts tray to be removed, so nothing is collected."""
        if not DRAFTS_ON:
            return
        if not isinstance(found, list):
            return
        with self.qlock:
            for d in found[:3]:
                if not isinstance(d, dict) or not str(d.get("for") or "").strip():
                    continue
                text, exact = inbox.cut(reply, str(d.get("first") or ""), str(d.get("last") or ""))
                if not exact:
                    print(f"drafts: the words given for a draft in {a['title']!r} are not in its reply ({str(d.get('first'))[:60]!r} … {str(d.get('last'))[:60]!r}); showing the whole reply", flush=True)
                who = " ".join(str(d["for"]).split())[:80]
                old = next((x for x in reversed(self.drafts) if x.get("state") == "open" and x.get("agent") == a["title"] and x.get("for", "").lower() == who.lower()), None)
                if old and old.get("text") == text:
                    continue
                new = {"id": int(time.time() * 1000) + len(self.drafts) % 997, "sid": a["sid"], "agent": a["title"], "for": who, "where": inbox.place(d.get("where")),
                       "text": text, "exact": exact, "at": time.time(), "state": "open", "older": []}
                if old:
                    old["state"] = "replaced"
                    new["older"] = ([{"text": old.get("edited") or old["text"], "at": old["at"], "exact": old.get("exact", True), "edited": bool(old.get("edited"))}] + old.get("older", []))[:5]
                self.drafts.append(new)
            del self.drafts[:-80]
            self.keep(DRAFTS, self.drafts)

    def inbox_act(self, name, body):
        """The Slack switch and cards, and the drafts tray. Nothing here posts or sends anything outside this Mac."""
        if name in ("slackin-set", "slackin-now") and (body.get("on") or name == "slackin-now"):
            return {"error": "Slack in the manager thread has been removed."}
        if name == "slackin-set":
            if "on" in body:
                self.slackin["on"] = bool(body.get("on"))
                if self.slackin["on"] and not self.slack_me():
                    self.slackin["on"] = False
                    return {"error": "Your Slack user id isn't set, so I can't tell which messages are for you."}
            if body.get("every"):
                self.slackin["every"] = max(5, min(120, int(body.get("every") or 15)))
            self.keep(SLACKIN, self.slackin)
            return {"ok": ("Your Slack messages will come here." if self.slackin.get("on") else "Slack messages will stay in Slack.") if "on" in body else "Saved."}
        if name == "slackin-now":
            if self.slack_busy:
                return {"error": "A Slack check is already running."}
            if not self.slack_me():
                return {"error": "Your Slack user id isn't set, so I can't tell which messages are for you."}
            threading.Thread(target=self.slack_check, daemon=True).start()
            return {"ok": "Checking Slack now. New messages appear in the thread."}
        if name.startswith("slackin-"):
            m = next((x for x in self.thread if x.get("id") == body.get("id") and x.get("kind") == "slack"), None)
            if not m:
                return {"error": "That Slack message is no longer in the thread."}
            if name == "slackin-dismiss":
                m["state"] = "dismissed"
                self.keep(THREAD, self.thread)
                return {"ok": ""}
            line = str(body.get("line") or "").strip() or SLACK_LINE
            if name == "slackin-send":
                a = next((x for x in self.slack_targets() if x["pid"] == body.get("pid")), None)
                if not a:
                    return {"error": "That agent is no longer open."}
                if not (a["tmux"] or a["term"]):
                    if not body.get("here"):
                        return {"error": f"It runs in {a['where']}, which this app can't type into."}
                    a, why = self.continue_here(a)
                    if not a:
                        return {"error": why}
                r = self.act("queue" if a["group"] == "working" else "send", {"pid": a["pid"], "text": self.slack_carry(line, m)})
                if "error" in r:
                    return r
                m.update(state="sent", sent_to=a["title"], sent_sid=a["sid"], line=line, sent_at=time.time())
                self.keep(THREAD, self.thread)
                return {"ok": f"Sent the whole message to {a['title']}" + (" (lined up: it is working)." if a["group"] == "working" else ".")}
            if name == "slackin-new":
                who = (m.get("slack") or {}).get("who") or "Slack"
                label = (NEW_PREFIX + f"Slack from {who}")[:60]
                folder = NEW_FOLDER or str(self.v.WORKSHOP)
                try:
                    STARTS.mkdir(parents=True, exist_ok=True)
                    note = STARTS / f"{int(time.time() * 1000)}.txt"
                    note.write_text(self.slack_carry(line, m))
                except OSError:
                    return {"error": "Couldn't prepare the instruction for the new agent."}
                acc = self.account(None)
                problem = self.start(acc, label, folder, prompt_file=note, extra=(self.rules_flag(label, folder, acc) + " " + NEW_EXTRA).strip())
                self._rows = (0.0, [])
                if problem:
                    return {"error": "It stopped straight away. Its terminal said: " + problem}
                m.update(state="sent", sent_to=label, line=line, sent_at=time.time(), started=True)
                self.keep(THREAD, self.thread)
                return {"ok": f"Started “{label}” with the whole message."}
            return {"error": "Unknown action."}
        d = next((x for x in self.drafts if x.get("id") == body.get("id")), None)
        if not d:
            return {"error": "That draft is no longer there."}
        if name == "draft-edit":
            text = str(body.get("text") or "")
            d["edited"] = text if text.strip() and text != d["text"] else None
        elif name in ("draft-done", "draft-dismiss"):
            d["state"], d["closed"] = ("done" if name == "draft-done" else "dismissed"), time.time()
        elif name == "draft-ask":
            line = str(body.get("line") or "").strip()
            if not line:
                return {"error": "Say what to change."}
            a = next((x for x in self.rows() if x["sid"] == d["sid"]), None) or next((x for x in self.rows() if x["title"] == d["agent"]), None)
            if not a:
                return {"error": "That agent is no longer open."}
            r = self.act("queue" if a["group"] == "working" else "send", {"pid": a["pid"], "text": f"{line}\n\n(About the draft for {d['for']} you wrote. Write the whole new version, so I can copy it as it is.)"})
            if "error" in r:
                return r
            d["asked"] = {"line": line, "at": time.time()}
        else:
            return {"error": "Unknown action."}
        with self.qlock:
            self.keep(DRAFTS, self.drafts)
        return {"ok": {"draft-done": "Marked as sent.", "draft-dismiss": "Put away.", "draft-ask": f"Asked {d['agent']} to change it.", "draft-edit": ""}.get(name, "")}

    def inbox_state(self):
        s = self.slackin
        today = s.get("day") == time.strftime("%Y-%m-%d")
        return {"slackin": {"on": bool(s.get("on")), "every": int(s.get("every") or 15), "checked": s.get("checked"), "note": s.get("note", ""), "busy": self.slack_busy,
                            "cost": float(s.get("cost") or 0) if today else 0.0, "n": int(s.get("n") or 0) if today else 0, "me": bool(self.slack_me()), "can": False,
                            "line": SLACK_LINE, "targets": [a["sid"] for a in self.slack_targets()]},
                "drafts": [d for d in self.drafts if d.get("state") == "open"][-40:] if DRAFTS_ON else []}

    # -- the Desk: each waiting agent's last reply, read once and turned into a card of decisions
    def orders(self):
        try:
            return ORDERS.read_text()
        except OSError:
            return DEFAULT_ORDERS

    def last_reply(self, sid):
        """(a key that changes with each new reply, what the user last asked, the reply) for an agent, or None."""
        st = self.scan(sid)
        with self.lock:
            t = st["cur"] if st["cur"] and st["cur"].get("text") else next((x for x in reversed(st["turns"]) if x.get("role") == "agent" and x.get("text")), None)
            if not t:
                return None
            return f"{t['id']}:{len(t['text'])}:{t.get('steps', 0)}", st.get("asked") or "", t["text"]

    def desk_prompt(self, a, asked, reply, ask):
        prec, recent = self.precedents(a, asked, reply), self.his_recent(a["sid"], asked)
        try:
            examples = {k: {"when": e["when"], "where": e["where"], "he": e["quote"]} for k, e in json.loads(EXAMPLES.read_text()).items()}
        except (OSError, ValueError, KeyError, TypeError):
            examples = {}
        try:
            project = self.project_for(a, asked, reply)
            decided = self.decisions_for(reply, project)
            people = self.people_in((asked or "") + " " + reply[-3000:])
        except Exception as e:                  # the record is extra: a reply still gets read without it
            print(f"brain: {e!r}", flush=True)
            project, decided, people = None, [], []
        self.based[a["sid"]] = dict(examples, **{x["key"]: x for x in prec + decided})
        try:
            playbook = PLAYBOOK.read_text().strip()[:24000]
        except OSError:
            playbook = ""
        know = ""
        if playbook:
            know += "\nHow the user decides, by kind of situation (drawn from his own past answers):\n" + playbook + "\n"
        if project:
            know += f"\nThe project this agent is on, from the record of the user's Slack, meetings, tickets and files ({project[1]}):\n{project[2]}\n"
        if decided:
            know += ("\nWhat the user himself has already decided that may bear on this (other people's asks are not listed; found by a word search, so some will not fit):\n"
                     + "\n".join(f"[{x['key']} · {x['when']} · {x['where']}] {x['what']}" + (f' His words: "{x["he"]}"' if x["he"] != x["what"] else "") for x in decided) + "\n")
        if people:
            know += "\nPeople named here:\n" + "\n".join("- " + l.lstrip("-• ") for l in people) + "\n"
        if re.search(r"\b(slack|email|e-mail|reply to|message to|draft)\b", reply[-2500:], re.I):
            try:
                know += "\nHow the user writes to people (for any message drafted for him to send himself):\n" + (BRAIN / "voice.md").read_text().strip()[:5000] + "\n"
            except OSError:
                pass
        if recent:
            know += "\nWhat the user has said to this agent earlier in this same conversation, oldest first:\n" + "\n".join("- " + x for x in recent) + "\n"
        if prec:
            know += ("\nHow the user really answered in the most similar earlier moments (found by a word search, so some will not fit):\n"
                     + "\n".join(f"[{x['key']} · {x['when']} · {x['where']}] the agent had said: …{x['agent']}\n   the user answered: {x['he']}" for x in prec) + "\n")
        question = ""
        if ask:
            question = "\nIt is also showing this choice in its terminal right now: " + ask["title"] + " | options: " + "; ".join(o["label"] for o in ask["options"] if o.get("kind") == "option")
        return f"""You prepare a decision card for the user about ONE of his Claude Code agents. It has stopped and is waiting on him. Do not use any tools; answer from the text below only. He is not a programmer: plain English, exact, short. Use only what the agent's reply says; never add ideas of your own. You are writing to the user himself: say "you", never "The user".

The user's standing orders (follow them; when one decides an answer, name it):
{self.orders().strip()}

Agent: {a['title']} (working in {self.v.place(a['cwd'])})
{"The last message to it was YOURS, sent for the user (not his own words)" if self.by_me(a['sid'], asked) else "The user's last message to it"}:
{asked[:1500]}

The agent's latest reply:
{reply[-7000:]}{question}
{know}
{POLICY_WORDS}

Return ONLY a JSON object, no other text:
{{"did": "at most 2 sentences: what it finished or found",
 "needs": [{{"q": "one decision or question it needs from the user, at most 22 words",
            "options": [{{"label": "2 to 6 words", "say": "the sentence to send the agent if he picks this"}}],
            "pick": 0, "why": "why that pick, at most 16 words; name the standing order or the agent's own reasoning it rests on",
            "based": "the D-number of the recorded decision, or the P-number or E-number of the ONE earlier answer of his, that this pick rests on, or empty"}}],
 "stop": "decision or report",
 "kind": "one of: {KINDS_TEXT}",
 "claim": "for a report: the one visible thing it says it made, changed or fixed, at most 20 words, or empty",
 "guess": "the message the user would most likely type back right now, in his words and at his usual length, or empty",
 "guess_based": "the D-, P- or E-number of the earlier answer or decision of his the guess rests on, or empty",
 "nothing": false,
 "finished": true,
 "look": "the one link or file path he should look at first, exactly as written in the reply, or empty",
 "routine": null,
 "drafts": []}}
"drafts": each message in the reply written for the user to send to another person (Slack, email, Jira, GitHub): {{"for": "who", "where": "slack|email|jira|github|other", "first": "its first 8 words, copied exactly", "last": "its last 8 words, copied exactly"}}. Empty if none.
Rules: first decide what kind of stop this is. "stop" is "decision" ONLY when the agent itself puts a question, a choice between options, or a request for permission to him. It is "report" when the agent reports work, shows a page, claims something is fixed or done, gives findings, or says where things stand, including when it ends with "let me know", "refresh and tell me", "take a look" or a list of what it could do next. For a report, "needs" is EMPTY: never turn a report into questions and never invent options for what he might say; he will look and then give his own direction. Fill "claim" and "look" instead. For a decision, one entry in "needs" per separate question the agent asked. "nothing" is true ONLY if the reply asks nothing of him at all. "finished" is true if the reply reports a piece of work done or something found out; false if it only acknowledges, confirms or restates. 2 to 4 options each, covering the real choices in the reply. "pick" is the index of the option you would recommend, or -1 if it is truly his call with nothing to go on. Set "routine" to {{"say": "the full reply to send the agent", "order": "in a few words, why this is yours to handle"}} ONLY if every need is ROUTINE under the rules above and none touches the ALWAYS-bring list; otherwise null. When in doubt, null.
His earlier answers and his words in this conversation are there for two things only: to pick what HE would pick, and to word every "say" the way he writes to agents (direct, short, his vocabulary; never his typos). A decision he has already recorded settles the same question when it comes up again: pick accordingly and put its D-number in "based" (it still goes to him if it is on the ALWAYS-bring list). Otherwise, when your pick follows one of the playbook's kinds of moment, or one of his earlier answers of the same kind, put the closest example's E-number or P-number in "based". Leave it empty when nothing really matches: a made-up link is worse than none. They never make something routine and never override the ALWAYS-bring list.
"guess" is a prediction of his real next message for every stop (for a report, what he would say after looking: often a pointed question, a correction or the next piece of work, not "continue"). Name the thing; no hedging. It is shown to him, never sent without his tap."""

    def read_run(self, prompt, model=MODELS["read"], timeout=240, tools=""):
        """One reading run. The model gets the prompt and nothing else, which costs about a tenth of a full Claude Code run. Returns its text."""
        p = subprocess.run([CLAUDE_BIN, "-p", "--model", model, "--output-format", "json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                            "--tools", tools, "--disable-slash-commands", "--no-session-persistence",
                            "--system-prompt", "You prepare short, exact decision cards for one person about his AI agents. You work only from the text you are given."],
                           input=prompt, capture_output=True, text=True, timeout=timeout, cwd=str(BRAIN if BRAIN.is_dir() else HOME),
                           env=dict(self.v.clean_env(), DISABLE_PROMPT_CACHING="1", PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", **self.claude_env()))
        try:
            d = json.loads(p.stdout)
        except ValueError:
            return "" if self.signed_out((p.stdout or "") + " " + (p.stderr or ""), background=True) else p.stdout or ""
        if self.signed_out(str(d.get("result") or ""), background=True):
            return ""
        day = time.strftime("%Y-%m-%d")
        if self.reads["day"] != day:
            self.reads = {"day": day, "n": 0, "cost": 0.0}
        self.reads["n"] += 1
        self.reads["cost"] += float(d.get("total_cost_usd") or 0)
        self.tally.add(self.manager_account()["id"], "manager", float(d.get("total_cost_usd") or 0))
        try:
            READS.write_text(json.dumps(self.reads))
        except OSError:
            pass
        return d.get("result") or ""

    def precedents(self, a, asked, reply, n=6):
        """His real answers in the most similar earlier moments: [{"key", "when", "where", "agent", "he"}]. A plain word search; no model."""
        words = []
        for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{3,}", reply[-1600:]):
            w = w.lower()
            if w not in words and w not in STOP:
                words.append(w)
        if not words or not BRAIN_DB.exists():
            return []
        try:
            db = sqlite3.connect(f"file:{BRAIN_DB}?mode=ro", uri=True, timeout=3)
            rows = db.execute("""select p.at, p.title, p.cwd, p.sid, p.agent_said, p.he_said, bm25(search) from search join precedents p on p.uuid = search.uuid
                                 where search match ? and p.first = 0 and length(p.he_said) between 4 and 1400 order by bm25(search) limit 40""",
                              (" OR ".join('"' + w.replace('"', "") + '"' for w in words[:40]),)).fetchall()
            db.close()
        except sqlite3.Error as e:
            print(f"brain: lookup failed: {e!r}", flush=True)
            return []
        scored, seen = [], set()
        for at, title, cwd, sid, agent, he, rank in rows:
            if he.strip() == (asked or "").strip() or he[:160] in seen:
                continue
            seen.add(he[:160])
            score = -rank * (1.6 if cwd and cwd == a["cwd"] else 1.0) * (1.3 if sid == a["sid"] else 1.0)     # the same project, and this very conversation, count for more
            scored.append((score, at, title or os.path.basename(cwd or ""), agent, he))
        scored.sort(reverse=True)
        out = []
        for i, (_, at, where, agent, he) in enumerate(scored[:n]):
            when = time.strftime("%b %-d", time.strptime(at[:10], "%Y-%m-%d")) if at[:10].count("-") == 2 else ""
            out.append({"key": f"P{i + 1}", "when": when, "where": where[:60], "agent": " ".join(agent[-420:].split()), "he": he.strip()[:700]})
        return out

    def rules_flag(self, title, cwd, acc=None):
        """The command-line option that adds the user's working rules (and the background of the project the agent's name and folder point to) to a new agent's instructions. '' when switched off, or when the account's engine can't take them."""
        eng = self.engine(acc or self.account())
        if not self.policy.get("rules", True) or not RULES.exists() or not eng:
            return ""
        try:
            text = RULES.read_text().strip()
            try:
                proj = self.project_for({"title": title or "", "cwd": cwd or ""}, "", "")
            except Exception:
                proj = None
            if proj:
                text += (f"\n\nBACKGROUND ON THIS PROJECT ({proj[1]}), from the record of his Slack, meetings, tickets and files. It can be out of date, and what he tells you always wins.\n" + proj[2])
            STARTS.mkdir(parents=True, exist_ok=True)
            f = STARTS / f"rules-{int(time.time() * 1000)}.txt"
            f.write_text(text + "\n")
            return eng.rules_option(f)
        except OSError:
            return ""

    def project_of(self, a):
        """The project card slug an agent belongs to (by its name, folder and latest words), or "". Cached until it says something new."""
        st = self.scan(a["sid"]) if a.get("sid") else {}
        with self.lock:
            asked, said = (st.get("asked") or ""), (st.get("said") or "")
        try:
            mtime = (PROJECTS / "index.json").stat().st_mtime
        except OSError:
            return ""
        sig = (a.get("title"), a.get("cwd"), len(asked), len(said), mtime)
        hit = self._proj.get(a.get("sid") or a.get("title"))
        if hit and hit[0] == sig:
            return hit[1]
        try:
            got = self.project_named(a.get("title") or "") or self.project_for(a, asked, said)
        except Exception:
            got = None
        if len(self._proj) > 400:
            self._proj.clear()
        self._proj[a.get("sid") or a.get("title")] = (sig, got[0] if got else "")
        return got[0] if got else ""

    def project_named(self, title):
        """The project whose name, or one of its other names, is in the agent's own name (the longest such name wins): (slug,) or None.
        An agent's name says what it is for more surely than what it last happened to talk about."""
        try:
            index = json.loads((PROJECTS / "index.json").read_text())
        except (OSError, ValueError):
            return None
        low, best = " " + re.sub(r"[^a-z0-9/-]+", " ", title.lower()) + " ", (None, 0)
        for slug, info in index.items():
            for w in (info.get("aliases") or []) + (info.get("keywords") or []) + [info.get("title") or ""]:
                w = " " + re.sub(r"[^a-z0-9/-]+", " ", str(w).lower()).strip() + " "
                if len(w) > 6 and w in low and len(w) > best[1]:
                    best = (slug, len(w))
        return (best[0],) if best[0] else None

    CARD_HEAD = re.compile(r"^[A-Z][A-Z ]{3,}$")

    def card_sections(self, slug):
        """A project card's sections, in order, exactly as written: [(heading, text)]. None if there is no such card."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", slug or ""):
            return None
        try:
            text = (PROJECTS / f"{slug}.md").read_text()
        except OSError:
            return None
        out, head, buf = [], "", []
        for line in text.splitlines():
            if self.CARD_HEAD.match(line.strip()):
                if head or "".join(buf).strip():
                    out.append((head, "\n".join(buf).strip()))
                head, buf = line.strip(), []
            else:
                buf.append(line)
        if head or "".join(buf).strip():
            out.append((head, "\n".join(buf).strip()))
        return out

    def card_meta(self, slug):
        """What a project's header shows, taken only from what its card says: {title, tickets, prs, links, stands, number, ship}.
        A field the card does not have is left empty (never guessed)."""
        try:
            mtime = (PROJECTS / f"{slug}.md").stat().st_mtime
            index = json.loads((PROJECTS / "index.json").read_text())
        except (OSError, ValueError):
            return None
        hit = self._cards_meta.get(slug)
        if hit and hit[0] == mtime:
            return dict(hit[1], watch=self.watch_for(hit[1]["tickets"]))
        secs = dict(self.card_sections(slug) or [])
        whole = "\n".join(secs.values())
        first = lambda sec: next((l.strip()[2:].strip() for l in (secs.get(sec) or "").splitlines() if l.strip().startswith("- ") and len(l.strip()) > 3), "")
        uniq = lambda xs: list(dict.fromkeys(xs))
        stands_text = secs.get("WHERE IT STANDS") or ""
        tickets = uniq(re.findall(r"\b[A-Z]{2,6}-\d{3,6}\b", stands_text) + re.findall(r"\b[A-Z]{2,6}-\d{3,6}\b", whole))[:3]
        prs = uniq(["#" + (x or y) for x, y in re.findall(r"\bPRs? #?(\d{3,6})\b|(?<![\w/#])#(\d{4,6})\b", stands_text + "\n" + whole)])[:3]
        links = uniq(re.findall(r"https?://[^\s)\]>\"']+", whole))[:2]
        ship = next((l.strip()[2:] for l in (stands_text + "\n" + (secs.get("STILL OPEN") or "")).splitlines()
                     if l.strip().startswith("- ") and re.search(r"\b(ship(s|ped|ping)?|launch(es|ed|ing)?|go(es)? live)\b[^.]{0,40}\b(on|by)\b\s+(\d{4}-\d\d-\d\d|(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2})", l, re.I)), "")
        meta = {"slug": slug, "title": (index.get(slug) or {}).get("title") or slug, "tickets": tickets, "prs": prs, "links": links,
                "stands": first("WHERE IT STANDS")[:260], "number": first("NUMBERS THAT MATTER")[:200], "ship": ship[:200]}
        self._cards_meta[slug] = (mtime, meta)
        return dict(meta, watch=self.watch_for(tickets))

    def watch_for(self, tickets):
        """The number he checks daily for a project, when the daily checks watch one of its tickets:
        {name, value, unit, delta_pct, good, link} from today's checks, or None. Never a guess: no watch, nothing."""
        try:
            src = DAILY / "checks.json"
            mtime = src.stat().st_mtime
            if getattr(self, "_watches", (0, []))[0] != mtime:
                self._watches = (mtime, json.loads(src.read_text()).get("watches") or [])
        except (OSError, ValueError):
            return None
        for w in self._watches[1]:
            if any(t in str(w.get("name") or "") for t in tickets):
                try:
                    return {"name": w["name"], "value": float(w["value"]), "unit": str(w.get("unit") or ""), "delta_pct": float(w["delta_pct"]) if w.get("delta_pct") not in (None, "") else None,
                            "good": str(w.get("good") or ""), "link": str(w.get("link") or ""), "shipped": str(w.get("ship_date") or "")}
                except (KeyError, TypeError, ValueError):
                    return None
        return None

    def project_for(self, a, asked, reply):
        """The project card that fits this agent, picked by the names and keywords in its title, folder and words: (slug, title, text) or None."""
        try:
            index = json.loads((PROJECTS / "index.json").read_text())
        except (OSError, ValueError):
            return None
        hay = " ".join([a.get("title") or "", os.path.basename(a.get("cwd") or ""), asked or "", reply[-3000:]]).lower()
        best, top = None, 0.0
        for slug, info in index.items():
            words = {str(w).lower() for w in (info.get("keywords") or []) + (info.get("aliases") or []) + [info.get("title") or ""] if len(str(w)) > 3}
            score = sum(min(3, hay.count(w)) * (2.0 if w in (a.get("title") or "").lower() else 1.0) for w in words)
            if score > top:
                best, top = slug, score
        if not best or top < 3:
            return None
        try:
            return best, index[best].get("title") or best, (PROJECTS / f"{best}.md").read_text().strip()[:4500]
        except OSError:
            return None

    def decisions_for(self, reply, project, n=6):
        """His own recorded decisions that bear on this reply: [{"key", "when", "where", "he", "what"}]. A word search; no model."""
        words = []
        for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{3,}", reply[-1600:]):
            w = w.lower()
            if w not in words and w not in STOP:
                words.append(w)
        if not words or not DECISIONS.exists():
            return []
        try:
            index = json.loads((PROJECTS / "index.json").read_text()) if project else {}
            mine = {x.lower() for x in (index.get(project[0]) or {}).get("aliases") or []} if project else set()
            db = sqlite3.connect(f"file:{DECISIONS}?mode=ro", uri=True, timeout=3)
            rows = db.execute("""select d.date, d.area, d.what, d.quote, bm25(dsearch) from dsearch join decisions d on d.id = dsearch.id
                                 where dsearch match ? and d.mine = 1 order by bm25(dsearch) limit 40""", (" OR ".join('"' + w.replace('"', "") + '"' for w in words[:40]),)).fetchall()
            db.close()
        except (sqlite3.Error, OSError, ValueError) as e:
            print(f"brain: decisions lookup failed: {e!r}", flush=True)
            return []
        scored = sorted(((-rank * (1.8 if area.lower() in mine else 1.0) * (1.15 if date >= "2026-10" else 1.0), date, area, what, quote) for date, area, what, quote, rank in rows), reverse=True)
        out = []
        for i, (_, date, area, what, quote) in enumerate(scored[:n]):
            try:
                when = time.strftime("%b %-d", time.strptime(date[:10], "%Y-%m-%d"))
            except ValueError:
                when = date or "no date on record"
            out.append({"key": f"D{i + 1}", "when": when, "where": area[:60], "he": (quote or what).strip()[:300], "what": what.strip()[:300], "decision": True})
        return out

    def people_in(self, text):
        """The who-is-who lines for people named in this text."""
        try:
            lines = [l.strip() for l in (BRAIN / "people.md").read_text().splitlines() if l.strip() and not l.startswith("WHO IS WHO")]
        except OSError:
            return []
        low = text.lower()
        hit = []
        for l in lines:
            name = re.split(r"[:(,–-]", l.lstrip("-• ").strip(), 1)[0].strip()
            first = name.split(" ")[0].lower() if name else ""
            if len(first) > 2 and (name.lower() in low or re.search(r"\b" + re.escape(first) + r"\b", low)):
                hit.append(l[:420])
        return hit[:8]

    def his_recent(self, sid, asked):
        """What he has said to this agent lately, oldest first (his words carry what he wants from this piece of work)."""
        st = self.scan(sid)
        with self.lock:
            said = [t["text"] for t in st["turns"] if t.get("role") == "you" and t.get("text") and not t["text"].startswith(FROM_MANAGER[:20])]
        return [" ".join(x.split())[:320] for x in said[-7:] if x.strip() != (asked or "").strip()][-6:]

    def picture(self, m):
        """Take a picture of the page a report points to and say what it shows about the agent's claim. Runs beside everything else."""
        look = str(m.get("look") or "").strip()
        target = look if look.startswith(("http://", "https://")) else look if look.lower().endswith((".html", ".htm")) and os.path.isfile(look) else ""
        if not target or not SHOT.exists() or (compat and not compat.SHOTS):      # no picture tool here (WSL): the card shows no picture
            return

        def run():
            try:
                SHOTS.mkdir(parents=True, exist_ok=True)
                prefix = SHOTS / str(m["id"])
                env = dict(self.v.clean_env(), PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
                env.pop("ELECTRON_RUN_AS_NODE", None)
                p = subprocess.run(["/bin/bash", str(SHOT), target, str(prefix)], capture_output=True, text=True, timeout=80, env=env, stdin=subprocess.DEVNULL)
                info = json.loads(([l for l in (p.stdout or "").splitlines() if l.strip().startswith("{")] or ["{}"])[-1])
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                info = {"ok": False, "error": str(e)[:200]}
            shot = {"ok": bool(info.get("ok")), "at": time.time(), "url": target, "title": str(info.get("title") or "")[:160], "status": info.get("http_status"),
                    "height": info.get("page_height"), "screens": info.get("screens"), "capped": bool(info.get("capped")), "login": bool(info.get("login_wall")),
                    "error": str(info.get("error") or "")[:240], "top": os.path.basename(str(info.get("top") or "")), "full": os.path.basename(str(info.get("full") or ""))}
            m["shot"] = shot
            self.keep(THREAD, self.thread)
            if shot["ok"] and shot["top"] and not shot["login"] and (SHOTS / shot["top"]).exists():
                try:
                    facts = f"the page title is “{shot['title']}”, it answered {shot['status']}, and the whole page is {shot['height']} px tall, which is {shot['screens']} screens at 900 px each"
                    seen = self.read_run(f"""Read the image file at {SHOTS / shot['top']}. It is a picture of the first screen (1440 by 900) of the page at {target}, taken just now. Facts about the page: {facts}.

One of the user's agents has just told him this about its work: {m.get('text', '')[:700]}
What it says it made, changed or fixed: {m.get('claim') or '(not stated)'}

In at most two plain sentences, written to the user ("you"), say what the picture and those facts show that bears on what the agent says. If they confirm it, say what you can see. If they contradict it, say exactly how. If the picture cannot settle it (for example the change is further down the page than the first screen), say so. Never guess at what is not in the picture. Do not describe the page in general, and do not list things a picture could never show (file paths, how the work was done).""", tools="Read")
                    m["seen"] = " ".join(seen.split())[:500]
                    self.keep(THREAD, self.thread)
                except (OSError, subprocess.SubprocessError) as e:
                    print(f"picture: could not read it: {e!r}", flush=True)
        threading.Thread(target=run, daemon=True).start()

    def by_me(self, sid, asked):
        mine = self.mine.get(sid)
        return bool(mine and asked and mine["text"][:200].strip() == asked[:200].strip())

    def his(self, a):
        """Is this agent the user's to answer right now: he switched the manager off for it, or he is writing to it."""
        if a["sid"] in self.policy.get("off", []):
            return "you asked me to leave this one to you"
        if self.typing[0] == a["sid"] and time.time() - self.typing[1] < 20:
            return "you were writing to it yourself"
        return ""

    def ask_shown(self, a, ask):
        """An agent is showing a multiple-choice question: that is the user's, put it in the thread as it is (no reading needed)."""
        sid = a["sid"]
        if any(m.get("sid") == sid and m.get("kind") == "ask" and m.get("state") == "open" and m.get("card", {}).get("picker") for m in self.thread):
            return
        if self.dismissed(sid, ask["key"]):          # he cleared this very question: it is not posted again, and no longer counted as needing him
            return
        for m in self.thread:               # its earlier question or report is out of date now that it asks this
            if m.get("sid") == sid and m.get("kind") in ("ask", "report") and m.get("state") == "open":
                m["state"] = "passed"
        card = {"needs": [{"q": ask["title"], "options": [], "pick": -1, "why": ""}], "look": "", "picker": True, "did": "It is asking you to choose.", "key": ask["key"],
                "question": {"title": ask["title"], "more": ask.get("more") or [], "options": [{"label": o["label"], "about": o.get("about", "")} for o in ask["options"] if o.get("kind") == "option"]}}
        got = self.last_reply(sid)
        self.reach(a, card, self.tell("ask", "It stopped to ask you a question.", a, card=card, state="open", full=got[2] if got else ""))

    def desk_card(self, a, key, asked, reply):
        """Read one waiting agent's last reply into a card (a short headless run on a cheaper model)."""
        sid = a["sid"]
        self.cards[sid] = {"key": key, "state": "reading", "at": time.time()}
        card = {"key": key, "state": "failed", "at": time.time()}
        try:
            out = self.read_run(self.desk_prompt(a, asked, reply, self.picker(a)))
            got = json.loads(out[out.index("{"):out.rindex("}") + 1])
            needs = []
            for n in (got.get("needs") or [])[:6]:
                opts = [{"label": str(o.get("label") or "")[:60], "say": str(o.get("say") or "")[:1200]} for o in (n.get("options") or [])[:4] if isinstance(o, dict) and o.get("say")]
                if opts:
                    pick = n.get("pick")
                    needs.append({"q": str(n.get("q") or "")[:300], "options": opts, "pick": pick if isinstance(pick, int) and 0 <= pick < len(opts) else -1, "why": str(n.get("why") or "")[:240],
                                  "based": (lambda x: {"when": x["when"], "where": x["where"], "quote": x["he"][:220], "decision": bool(x.get("decision"))} if x else None)(self.based.get(sid, {}).get(str(n.get("based") or "").strip()))})
            routine = got.get("routine") if isinstance(got.get("routine"), dict) and got["routine"].get("say") else None
            self.drafts_from(a, reply, got.get("drafts"))      # a draft for someone else goes to the drafts tray, cut from the reply word for word
            card = {"key": key, "state": "ready", "at": time.time(), "did": str(got.get("did") or "")[:600], "needs": needs, "nothing": bool(got.get("nothing")) and not needs,
                    "look": str(got.get("look") or "")[:400], "finished": got.get("finished") is not False,
                    "stop": "report" if str(got.get("stop") or "").strip().lower().startswith("report") and not needs else "decision",
                    "kind": (lambda k: k if k in STOP_KINDS else "other")(str(got.get("kind") or "").strip().lower().replace("x", "X") if "need to do" in str(got.get("kind") or "") else str(got.get("kind") or "").strip().lower()),
                    "claim": str(got.get("claim") or "")[:200], "guess": self.guess_of(sid, got, needs), "routine": {"say": str(routine["say"])[:2000], "order": str(routine.get("order") or "")[:300]} if routine else None}
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as e:
            print(f"desk: could not read {a['title']!r}: {e!r}", flush=True)
        self.cards[sid] = card
        live = {x["sid"] for x in self.rows()}
        self.cards = {k: c for k, c in self.cards.items() if k in live or time.time() - c.get("at", 0) < 86400}
        self.keep(CARDS, self.cards)
        if card["state"] != "ready":
            return self.tell("note", f"{a['title']} stopped, and I couldn't read its reply. Open it to see.", a, full=reply)
        for m in self.thread:                               # anything I asked or showed about this agent's earlier reply is out of date now
            if m.get("sid") == sid and m.get("kind") in ("ask", "report") and m.get("state") == "open":
                m["state"] = "answered" if m.get("answer") or (m.get("card") or {}).get("picker") else "passed"     # a live question only leaves its screen once it is answered
        routine = card.get("routine")
        if card.get("stop") == "report" and not card["needs"]:      # it reported, showed or claimed something: show him that, with a picture, and let him give his own direction
            if not card.get("finished", True) or self.notify_mode(a) == "decisions":
                return None
            m = self.tell("report", card["did"], a, full=reply, look=card.get("look", ""), claim=card.get("claim", ""), stop_kind=card.get("kind", "other"),
                          draft=(routine or {}).get("say", ""), guess=card.get("guess"), state="open")
            self.picture(m)
            return m
        streak = self.mine.get(sid, {}).get("n", 0) if self.by_me(sid, asked) else 0
        why_not = ""
        if routine:
            why_not = ((f"it runs in {a['where']}, which this app can't type into" if not (a["tmux"] or a["term"]) else "") or self.his(a) or (AUTO_OFF if not (self.policy.get("auto", False) or (card.get("kind") in self.policy.get("auto_kinds", []) and card.get("kind") not in NEVER_AUTO)) else "") or ("it touches something that leaves this Mac or deletes" if SENSITIVE.search(reply[-2500:] + " " + routine["say"]) else "")
                       or (f"I have already answered it {streak} times in a row without you" if streak >= IN_A_ROW else ""))
        if routine and not why_not and not self.picker(a):
            now = next((x for x in self.rows() if x["sid"] == sid), None)
            if now and now["group"] == "waiting" and (self.last_reply(sid) or [""])[0] == key:      # still stopped on this same reply
                sent = FROM_MANAGER + routine["say"]
                r = self.act("send", {"pid": now["pid"], "text": sent})
                if "error" not in r:
                    self.mine[sid] = {"text": sent, "n": streak + 1}
                    self.handled.append({"at": time.time(), "agent": a["title"], "say": routine["say"], "order": routine["order"]})
                    del self.handled[:-40]
                    return self.tell("did", card["did"], a, full=reply, said=routine["say"], why=routine["order"], look=card.get("look", ""))
        if self.his(a) and not card["needs"]:               # he is on it himself: just note what it did
            return self.tell("note", card["did"], a, full=reply, look=card.get("look", "")) if card.get("finished", True) else None
        if card["needs"] or routine:                        # his to decide (or not mine to settle): ask, with the answers ready
            if not card["needs"] and routine:
                card["needs"] = [{"q": f"I would have answered this myself, but {why_not or 'it changed while I was reading'}. Send my answer?",
                                  "options": [{"label": "Yes, send that", "say": routine["say"]}, {"label": "Not yet", "say": "Not yet. Hold there until I say."}], "pick": 0 if why_not == AUTO_OFF else -1, "why": routine.get("order", "")}]
            self.reach(a, card, self.tell("ask", card["did"], a, full=reply, card={"needs": card["needs"], "look": card.get("look", "")}, state="open", stop_kind=card.get("kind", "other"), guess=card.get("guess"),
                                          note=f"I would normally answer this myself, but {why_not}." if why_not else ""))
        elif card.get("finished", True) and self.notify_mode(a) != "decisions":     # a line each time it finishes something; a bare "understood" is not worth one
            self.tell("note", card["did"], a, full=reply, look=card.get("look", ""))

    def guess_of(self, sid, got, needs):
        """What the read thinks he would type back, with the earlier answer or decision of his it rests on: {"text", "based"} or None.
        With no guess from the read, the answers it picked stand in for one."""
        text = " ".join(str(got.get("guess") or "").split())[:900] if isinstance(got, dict) else ""
        picked = "\n".join(n["options"][n["pick"]]["say"] for n in needs if n.get("pick", -1) >= 0)
        text, made = (text, "read") if text else (picked, "picks") if picked else ("", "")
        if not text:
            return None
        ref = self.based.get(sid, {}).get(str(got.get("guess_based") or "").strip()) if isinstance(got, dict) else None
        based = {"when": ref["when"], "where": ref["where"], "quote": ref["he"][:260], "decision": bool(ref.get("decision"))} if ref else next((n["based"] for n in needs if n.get("based")), None)
        return {"text": text, "based": based, "from": made}

    def guess_offer(self, sk):
        """The same bar as for drafts (EARN_N answers, EARN_RATE of them right), measured on the guesses: it only ever asks; nothing is switched on here."""
        ok, n, right = scoring.earned(self.guesses, sk, EARN_N, EARN_RATE)
        if not ok or sk in NEVER_AUTO or sk not in STOP_KINDS or sk in self.policy.get("auto_kinds", []) or sk in self.policy.get("offered", []):
            return
        self.policy["offered"] = self.policy.get("offered", []) + [sk]
        self.keep(POLICY, self.policy)
        self.tell("offer", f"You sent my guess at your answer word for word {right} of the {n} times an agent stopped on “{sk}”. Want me to answer those by myself from now on? "
                           "Anything that leaves this Mac, deletes, or needs your eye still comes to you, and you can take it back any time under Rules & record.", offer_kind=sk, state="open")

    def full_reply(self, mid):
        """{"text", "agent", "at"} for one thread line: the agent's reply exactly as it wrote it, kept when the line was written.
        Lines from before that was kept fall back to the agent's conversation, if it is still on this Mac."""
        try:
            mid = int(mid)
        except (TypeError, ValueError):
            return {"error": "No such line."}
        m = next((x for x in self.thread if x.get("id") == mid and x.get("from") == "manager"), None)
        if not m:
            return {"error": "That line is no longer in the thread."}
        try:
            return {"text": (REPLIES / f"{mid}.txt").read_text(), "agent": m.get("agent", ""), "at": m["at"], "kept": True}
        except OSError:
            pass
        if m.get("sid"):
            st = self.scan(m["sid"])
            with self.lock:
                turns = [t for t in st["turns"] if t.get("role") == "agent" and t.get("text") and (t.get("end") or t.get("at") or 0) <= m["at"] + 1]
            if turns:
                t = turns[-1]
                return {"text": t["text"], "agent": m.get("agent", ""), "at": t.get("end") or t.get("at"), "kept": False}
        return {"error": "What it wrote then is no longer on this Mac."}

    SIGNED_OUT = ("Not logged in", "Please run /login", "Invalid API key", "OAuth token has expired")

    def signed_out(self, text, background=False):
        """Claude answered a manager run with only its own "not signed in" line. Say so in the thread with a Sign in
        button (the page opens a terminal on the manager's account to sign in there), instead of showing that line.
        Background runs (briefs, cards) say it at most once an hour. True if it was that line."""
        t = (text or "").strip()
        if not t or len(t) > 400 or not any(x in t for x in self.SIGNED_OUT):
            return False
        acc = self.manager_account()
        if background and time.time() - getattr(self, "_told_signed_out", 0) < 3600:
            return True
        self._told_signed_out = time.time()
        self.tell("reply", "I'm signed out of Claude, so I couldn't do that. Press Sign in: it opens a terminal here. "
                  "If it doesn't ask you to sign in by itself, type /login in it and follow the steps. Then send your message again.",
                  signin=acc["id"])
        return True

    def tell(self, kind, text, a=None, full="", **more):
        """Say something in the thread with the user. full: the agent's own reply this line is about, word for word;
        it is kept in a file of its own (copied, never retyped by a model) and shown when he opens the line."""
        with self.qlock:
            m = dict({"id": int(time.time() * 1000) + len(self.thread) % 997, "at": time.time(), "from": "manager", "kind": kind, "text": text[:9000]}, **more)
            if a:
                m.update(sid=a["sid"], agent=a["title"])
            if full and full.strip():
                try:
                    REPLIES.mkdir(parents=True, exist_ok=True)
                    (REPLIES / f"{m['id']}.txt").write_text(full)
                    m["full"] = len(full)
                    for old in sorted(REPLIES.glob("*.txt"))[:-800]:
                        old.unlink()
                except OSError as e:
                    print(f"replies: could not keep the reply for {m['id']}: {e!r}", flush=True)
            self.thread.append(m)
            del self.thread[:-400]
            self.keep(THREAD, self.thread)
        return m

    def reach(self, a, card, m=None):
        """He is needed and may be away from the Mac: his phone (and a Slack channel, if he set up a webhook)."""
        if m and self.policy.get("phone", True):
            threading.Thread(target=self.phone_alert, args=(m,), daemon=True).start()
        hook = self.policy.get("slack_hook") or ""
        if HOOK.fullmatch(hook) and self.policy.get("slack", True):
            qs = "; ".join(n["q"] for n in card["needs"])[:500]
            text = f"Agents: {a['title']} needs you. {card.get('did', '')[:300]} Needs: {qs} (Answer in the Agents app.)"
            threading.Thread(target=lambda: print(f"reach: Slack channel post about {a['title']!r}: {self.hook_post(hook, text) or 'posted'}", flush=True), daemon=True).start()

    def continue_here(self, a):
        """Bring an agent this app cannot type into under this app. Returns (its row here, "") or (None, why not).
        A terminal agent is closed there and reopened here. VS Code owns its agent's process and this app cannot
        close it, so that one is continued from a copy with the whole history; the VS Code tab stays as it was."""
        v = self.v
        if a["tmux"] or a["term"]:
            return a, ""
        if a["group"] != "waiting":
            return None, "Wait until it has finished what it is doing."
        if not a["sid"]:
            return None, "Its conversation can't be found on this Mac."
        old, copy = a["sid"], a["where"] == "VS Code" or FORK_ALWAYS
        if copy:
            acc = self.account(a.get("account"))
            eng = self.engine(acc)
            if not eng:
                return None, f"This app has no “{acc['engine']}” engine installed."
            code = self.code_for(acc, None, old)
            name = v.tmux_start(a["title"], a["cwd"] or HOME, eng.start_command(acc, a["title"], a["cwd"] or HOME, resume=old, fork=True,
                                                                               extra=self.rules_flag(a["title"], a["cwd"], acc), code=code))
            self.mark_code(name, code)
            problem = self.started(name)
            if problem:
                return None, "It didn't open here. Its terminal said: " + problem
        else:
            r = self.act("move", {"pid": a["pid"]})
            if "error" in r:
                return None, r["error"]
            name = ""
        row = None
        for _ in range(45):                 # until it is up and sitting at its prompt
            time.sleep(2)
            self._rows = (0.0, [])
            row = next((x for x in self.rows() if x["tmux"] and (x["tmux"] == name if copy else x["sid"] == old)), None)
            if row and row["group"] == "waiting" and row["age"] > 2500:
                break
        else:
            return None, "It opened here but has not finished loading. Find it in the list and answer it there."
        if copy:
            new = row["sid"]
            self.policy["left"] = (self.policy.get("left", []) + [old])[-200:]
            self.keep(POLICY, self.policy)
            got = self.last_reply(new)
            if old in self.cards:           # the copy starts on the same reply: it has been read already
                self.cards[new] = dict(self.cards[old], key=got[0] if got else self.cards[old].get("key"))
            for m in self.thread:
                if m.get("sid") == old and m.get("kind") == "ask" and m.get("state") == "open":
                    m["sid"] = new
            self.keep(THREAD, self.thread)
        return row, ""

    def phone_row(self):
        return next((x for x in self.rows() if x["tmux"] and x["title"] == PHONE_TITLE), None)

    def phone_session(self):
        """The session he reads on his phone, started if it is not running. Returns its row, or None if it would not start."""
        row = self.phone_row()
        if row:
            return row
        v = self.v
        try:
            STARTS.mkdir(parents=True, exist_ok=True)
            note = STARTS / f"{int(time.time() * 1000)}.txt"
            note.write_text(PHONE_BRIEF.replace("{ctl}", str(CTL)))
        except OSError:
            return None
        command = f"VIBE_KEY={shlex.quote(str(KEY))} VIBE_BY=manager " + engines.get("claude").start_command(
            self.manager_account(), PHONE_TITLE, str(v.WORKSHOP), prompt_file=note,
            extra=f"--model {shlex.quote(MODELS['phone'])} --remote-control {shlex.quote(PHONE_NAME)}")
        problem = self.started(v.tmux_start(PHONE_TITLE, str(v.WORKSHOP), command))
        self._rows = (0.0, [])
        if problem:
            print(f"phone: its session would not start: {problem}", flush=True)
            return None
        for _ in range(60):                 # wait for it to be up and to have answered "Ready"
            time.sleep(2)
            self._rows = (0.0, [])
            row = self.phone_row()
            if row and row["group"] == "waiting" and row["age"] > 3000 and self.last_reply(row["sid"]):
                return row
        return self.phone_row()

    def phone_text(self, m):
        card, lines = m.get("card") or {}, [f"[Agents app] ask {m['id']}: {m.get('agent', 'An agent')} needs you.", f"What it did: {m['text'][:600]}"]
        if m.get("note"):
            lines.append(m["note"])
        if card.get("look"):
            lines.append(f"Look at: {card['look']}")
        first = ""
        a = next((x for x in self.rows() if x["sid"] == m.get("sid")), None)
        ask = self.picker(a) if a and card.get("picker") else None
        if ask:
            first = ask["title"]
            lines.append(f"Live question it is showing: {ask['title']}")
            lines.append("  " + "   ".join(f"{o['n']}) {o['label']}" for o in ask["options"] if o.get("kind") == "option"))
        else:
            for i, n in enumerate(card.get("needs") or []):
                first = first or n["q"]
                lines.append(f"Q{i + 1}: {n['q']}")
                lines.append("  " + "   ".join(f"{k + 1}) {o['label']}" + (" (suggested)" if k == n.get("pick") else "") for k, o in enumerate(n["options"])))
        lines.append(f"Push line: {m.get('agent', 'An agent')} needs you: {first[:110]}")
        return "\n".join(lines)

    def phone_alert(self, m):
        """A question has sat open while he is away from the app: put it in front of him on his phone."""
        time.sleep(PHONE_WAIT)
        for _ in range(40):                 # he is in the app right now: he can see it there; look again in a minute
            cur = next((x for x in self.thread if x.get("id") == m["id"]), None)
            if not cur or cur.get("state") != "open" or not self.policy.get("phone", True):
                return
            if time.time() - self.focused_at > PHONE_AWAY:
                break
            time.sleep(60)
        else:
            return
        with self.phone_lock:
            row = self.phone_session()
            if not row:
                return print("phone: could not reach its session; the question stays in the app", flush=True)
            r = self.act("queue" if row["group"] == "working" else "send", {"pid": row["pid"], "text": self.phone_text(cur)})
            print(f"phone: {'sent' if 'error' not in r else 'could not send'} the question about {m.get('agent')!r}" + (f": {r.get('error')}" if "error" in r else ""), flush=True)
            time.sleep(4)

    def hook_post(self, hook, text):
        """Post one message through a Slack webhook. Returns '' if Slack took it, else what went wrong."""
        try:
            req = urllib.request.Request(hook, data=json.dumps({"text": text}).encode(), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return "" if 200 <= r.status < 300 else f"Slack answered {r.status}"
        except urllib.error.HTTPError as e:
            return f"Slack answered {e.code} {e.read()[:80].decode('utf-8', 'replace').strip()}"
        except (OSError, ValueError) as e:
            return str(e)[:120]

    def keep_said(self, mid, text, files=()):
        """His message, whole, in its own file, and what he attached to it: both go with anything sent to an agent about it."""
        try:
            SAID.mkdir(parents=True, exist_ok=True)
            (SAID / f"{mid}.txt").write_text(text)
            if files:
                (SAID / f"{mid}.files.json").write_text(json.dumps(list(files)))
            for old in sorted(SAID.glob("*.txt"))[:-600]:
                old.unlink()
                old.with_suffix(".files.json").unlink(missing_ok=True)
        except OSError as e:
            print(f"said: could not keep message {mid}: {e!r}", flush=True)

    def said(self, mid):
        """(his words, the file they are kept in) for one of his messages in the thread, or None."""
        try:
            mid = int(mid)
        except (TypeError, ValueError):
            return None
        m = next((x for x in self.thread if x.get("id") == mid and x.get("from") == "you"), None)
        if not m:
            return None
        path = SAID / f"{mid}.txt"
        try:
            return path.read_text(), str(path)
        except OSError:
            return m.get("text") or "", ""

    def said_files(self, mid):
        """The pictures and files he attached to one of his messages, those that are still there."""
        try:
            return self.attached(json.loads((SAID / f"{int(mid)}.files.json").read_text()))
        except (OSError, ValueError, TypeError):
            return []

    def hear(self, text, files=(), mid=0):
        """The user said something in the thread: work out what he wants and do it, in one short run."""
        self.thinking = True
        try:
            if not files and (recall.asks_record(text) or text.rstrip().endswith("?")) and self.from_record(text):
                return
            recent = "\n".join(f"[{('the user, message ' + str(m['id'])) if m['from'] == 'you' else 'Manager'}{' about ' + m['agent'] if m.get('agent') else ''}] {m['text'][:3000 if m['from'] == 'you' else 500]}" + (f" (I told it: {m['said'][:200]})" if m.get("said") else "")
                               + (" (OPEN question to the user: " + "; ".join(n["q"] for n in m["card"]["needs"]) + ")" if m.get("kind") == "ask" and m.get("state") == "open" else "")
                               for m in self.thread[-16:])
            prompt = f"""{BRIEF.read_text() if BRIEF.exists() else DEFAULT_BRIEF}

{POLICY_WORDS}

The user's standing orders:
{self.orders().strip()}

The thread so far (most recent last):
{recent}

The user just said: {text or "(no words, only the attachments below)"}
{("He attached these (pictures or files). Look at each with the Read tool before you answer. Like his words, they go to any agent you send a message to about this, attached by the app: do not describe them in place of passing them on, and do not paste their paths yourself:" + chr(10) + chr(10).join(files) + chr(10)) if files else ""}
If he asks where something stands, what was decided, who said what, or anything else about his projects since June 2026, answer from the record before anything else: project cards are in {PROJECTS} (one file per project; index.json lists them with their other names), who is who is {BRAIN / "people.md"}, and every recorded decision is in the SQLite file {DECISIONS} (table decisions: date, area, who, kind, what, quote, source; mine = 1 marks his own). Read the card with the Read tool, quote dates and his own words. Other people's asks in the record are not his decisions.

PASSING HIS WORDS ON. Anything you send an agent while handling this message automatically carries his whole message above, word for word, underneath your own line: the app attaches it, you do not. So never retype, shorten, reword or summarise what he wrote or pasted (Slack messages, emails, tickets, notes, numbers). Your line to the agent is one or two sentences saying what he wants done with it, and nothing of your own about what the pasted material says. If what he wants passed on is in an EARLIER message of his in the thread, put `--with <that message's number>` straight after the agent in the command (for example `{CTL} send 1234 --with 1796146733872 "Draft a reply to this for him to review."`) and that message is carried in full too. In your reply to him, say his message went in full.

STARTING A NEW AGENT for something he asks: run `{CTL} start "<short label>" "<one or two sentences saying what he wants done>"`. The new agent's first instruction is your line with his whole message under it, attached by the app, so it starts working at once. Never start an agent without that line, and do not send it the same thing again afterwards. Add `--in <folder>` only when the work clearly belongs in another folder.

Do what he asked now, using agentctl (start with `{CTL} list` if you need the current state). If he is answering an open question about an agent, pass his answer to that agent with `{CTL} send`. If he gives you a lasting rule or preference ("from now on", "always", "never", "stop telling me", "don't ask me about"), that is NOT a message for any agent: do not send it to agents now. You have no memory between messages, so it only holds if you write it down: add it as ONE plain line to his standing orders file at {ORDERS} (keep every existing line; create the file if missing), and tell him the line you added. Never promise future behaviour you did not write there. A rule can never loosen the ALWAYS-bring list above; if he asks for that, say so instead of writing it.

Then reply to him in at most 3 short sentences saying exactly what you did, or what you need from him. Plain English. Say "you", never "The user"."""
            p = subprocess.run([CLAUDE_BIN, "-p", prompt, "--model", MODELS["reply"]], capture_output=True, text=True, timeout=420, cwd=str(self.v.WORKSHOP),
                               stdin=subprocess.DEVNULL, env=dict(self.v.clean_env(), VIBE_BY="manager", VIBE_SAID=str(mid or ""), VIBE_KEY=str(KEY), PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", **self.claude_env()))
            if not self.signed_out((p.stdout or "") + " " + (p.stderr or "")):
                self.tell("reply", (p.stdout or "").strip()[-2500:] or "I couldn't work that out. Say it another way?")
        except (subprocess.SubprocessError, OSError) as e:
            self.tell("reply", f"I couldn't do that just now ({e}). Try again.")
        finally:
            self.thinking = False

    def from_record(self, text):
        """A question about the past: the app searches the record itself and the model answers only from what it found,
        citing it; the app then shows those rows as sources. Returns True when it answered (or refused)."""
        if recall.out_of_scope(text):
            self.tell("reply", recall.out_of_scope(text), record="refused")
            return True
        if not recall.asks_record(text):
            return False
        try:
            found = recall.lookup(text, DECISIONS, PROJECTS, BRAIN / "people.md", str(self.v.WORKSHOP))
        except Exception as e:                      # the record is extra: the question still goes to the manager
            print(f"record: lookup failed: {e!r}", flush=True)
            return False
        if not found["rows"]:                      # nothing on record: the manager works it out instead of saying "not covered"
            return False
        prompt = f"""The user asked his manager about his own record: {text}

The app has already searched the record (his decisions and other people's asks since 1 June 2026, his project cards, and who is who) and found the rows below. Answer from these rows only.
- Every sentence lists the rows it comes from in "rows"; "rows" is never empty. The app deletes any sentence that has no row, so a fact with no row is lost.
- Give the date and the person in each sentence.
- Quote his own words where a row has them.
- A row marked NOT his decision is someone else's ask or suggestion, or an agent's call: say whose it is, and never present it as his decision.
- Where rows disagree, the later date wins; say so.
- If the rows do not answer what he asked, say plainly "The record does not cover that." and, in one sentence, the nearest thing it does hold.
- Nothing before 1 June 2026 counts. Write to him as "you", never "The user". Plain English, at most 6 short sentences.

ROWS
{recall.for_prompt(found)}

Return ONLY this JSON, no other text: {{"answer": [{{"say": "one sentence", "rows": ["R3"]}}]}}"""
        try:
            out = self.read_run(prompt, model=MODELS["reply"], timeout=180)
        except (subprocess.SubprocessError, OSError) as e:
            self.tell("reply", f"I couldn't look that up just now ({e}). Try again.")
            return True
        try:
            got = json.loads(out[out.index("{"):out.rindex("}") + 1])
            parts = []
            for x in got.get("answer") or []:
                say = str((x or {}).get("say") or "").strip() if isinstance(x, dict) else ""
                refs = [str(r) for r in x.get("rows") or [] if re.fullmatch(r"R\d+", str(r))] if say else []
                if say and not refs and "does not cover" not in say.lower():      # a fact with nothing on record behind it is not shown
                    continue
                if say:
                    end = say[-1] if say[-1] in ".!?" else ""
                    parts.append((say[:-1] if end else say) + (" [" + ", ".join(refs) + "]" if refs else "") + (end or "."))
            text = " ".join(parts)
        except (ValueError, AttributeError, TypeError):
            text = out or ""
        if not text.strip() or "does not cover" in text.lower():   # the record has no answer: hand it to the manager, which can look at the data
            return False
        said, sources = recall.cite(" ".join(text.split()), found)
        self.tell("reply", said or "I couldn't work that out. Say it another way?", record="answer", sources=sources)
        return True

    def brief_if_new_day(self):
        """One short brief at the start of the day, built from what is already on record (no model run)."""
        day = time.strftime("%Y-%m-%d")
        if self.policy.get("briefed") == day or time.localtime().tm_hour < 6:
            return
        rows = [a for a in self.rows() if self.manages(a)]
        if not rows:
            return
        self.policy["briefed"] = day
        self.keep(POLICY, self.policy)
        each, sums = self.needs_now()           # the same count the header, the Focus rail and the Dock badge show
        hour = time.localtime().tm_hour
        nd, nl = len(sums["decide"]), len(sums["look"])
        lines = [f"Good {'morning' if hour < 12 else 'afternoon' if hour < 18 else 'evening'}. {len(rows)} agent{'s' if len(rows) != 1 else ''} open: {sum(a['group'] == 'working' for a in rows)} working, "
                 f"{nd} waiting on {'a decision' if nd == 1 else 'decisions'} from you" + (f", {nl} finished for you to look at when you can." if nl else ".")]
        for a in rows[:12]:
            did = (self.cards.get(a["sid"]) or {}).get("did") or ""
            where = {"decide": "needs your decision (its question is in this thread)", "look": "finished, look when you can", "working": "working"}.get(each.get(a["sid"]), "stopped, nothing new")
            lines.append(f"- {a['title']}: {where}." + (f" Last: {did[:220]}" if did else ""))
        done = [h for h in self.handled if time.time() - h["at"] < 16 * 3600]
        if done:
            lines.append(f"Since yesterday I answered {len(done)} routine question{'s' if len(done) != 1 else ''} myself; each is in the thread above.")
        self.tell("brief", "\n".join(lines))

    def checks_if_new_day(self):
        """Once a day: run the daily checks (Search Console, AI visibility, project watches) and post them in the thread."""
        day = time.strftime("%Y-%m-%d")
        if self.policy.get("checked") == day or time.localtime().tm_hour < 6 or not (DAILY / "daily.py").exists():
            return
        self.policy["checked"] = day
        self.keep(POLICY, self.policy)

        def run():
            env = dict(self.v.clean_env(), DAILY_DIR=str(DAILY), PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
            try:
                seen = DAILY / "ai-visibility.json"
                if (DAILY / "fetch_ai_visibility.sh").exists() and (not seen.exists() or time.time() - seen.stat().st_mtime > 6 * 86400):
                    subprocess.run(["/bin/bash", str(DAILY / "fetch_ai_visibility.sh")], capture_output=True, timeout=300, cwd=str(DAILY), env=env, stdin=subprocess.DEVNULL)      # BrightEdge counts by week: once a week is enough
                p = subprocess.run([sys.executable, str(DAILY / "daily.py")], capture_output=True, text=True, timeout=240, cwd=str(DAILY), env=env, stdin=subprocess.DEVNULL)
                out = DAILY / "latest.md"
                if p.returncode == 0 and out.exists() and time.time() - out.stat().st_mtime < 900:
                    self.tell("checks", out.read_text().strip(), **self.checks_card(day))
                else:
                    self.tell("reply", "The daily checks did not run this morning: " + ((p.stderr or p.stdout or "no output").strip().splitlines() or ["no output"])[-1][:300])
            except (OSError, subprocess.SubprocessError) as e:
                self.tell("reply", f"The daily checks did not run this morning: {e}")
        threading.Thread(target=run, daemon=True).start()

    def checks_card(self, day):
        """Keep today's checks as data (checks.json, written by daily.py) for the card the app draws: {"checks": file name} or {}.
        Kept one file a day under the daily folder; the thread message only names it, so the thread stays small."""
        src = DAILY / "checks.json"
        try:
            if not src.is_file() or time.time() - src.stat().st_mtime > 900:
                return {}
            data = json.loads(src.read_text())
            cards = DAILY / "cards"
            cards.mkdir(parents=True, exist_ok=True)
            name = f"{re.sub(r'[^0-9-]', '', day)}.json"
            (cards / name).write_text(json.dumps(data))
            for old in sorted(cards.glob("*.json"))[:-90]:
                old.unlink()
            return {"checks": name}
        except (OSError, ValueError) as e:
            print(f"checks: card not kept: {e!r}", flush=True)
            return {}
    # -- names he gives agents in the app
    def rename(self, a, name):
        """Give an agent a name of his choosing. It is kept by conversation id, so it sticks across restarts and
        reopenings, on every engine; whatever was kept under its old name (who may ping him, the thread) follows it."""
        name = " ".join(str(name or "").split())[:80].strip()
        if not name:
            return {"error": "Give it a name."}
        if a.get("manager") or (a.get("tmux") and a["title"] in HELPER_TITLES + (PHONE_TITLE,)):
            return {"error": "The manager's own sessions keep their names: the app finds them by it."}
        if not a.get("sid"):
            return {"error": "It hasn't started its conversation yet. Try again in a moment."}
        old = a["title"]
        if name == old:
            return {"ok": ""}
        if any(x["title"] == name and x["sid"] != a["sid"] for x in self.rows()):
            return {"error": "Another open agent already has that name."}
        was = (self.names.get(a["sid"]) or {}).get("was") or old
        self.names[a["sid"]] = {"name": name, "was": was, "at": time.time()}
        self.keep(NAMES, self.names)
        notify = dict(self.policy.get("notify", {}))          # who may ping him is kept by name: move it
        if old in notify:
            notify[name] = notify.pop(old)
            self.policy["notify"] = notify
            self.keep(POLICY, self.policy)
        moved = 0
        for m in self.thread:                                  # the thread names the agent on each message
            if m.get("sid") == a["sid"] and m.get("agent") == old:
                m["agent"] = name
                moved += 1
        if moved:
            self.keep(THREAD, self.thread)
        for i in self.ideas:
            if i.get("sid") == a["sid"]:
                i["agent"] = name
        for r in self.watch.get("rules", []):                  # "for which agents" in a watch is a list of names
            names = [x.strip() for x in str(r.get("agents") or "").split(",")]
            if old in names:
                r["agents"] = ", ".join(name if x == old else x for x in names if x)
                self.keep(WATCH, self.watch)
        self._rows = (0.0, [])
        return {"ok": f"Renamed to “{name}”."}

    # -- start fresh: a long conversation hands over to a new agent through a note it writes
    def fresh_view(self, sid):
        f = self.fresh.get(sid)
        return {k: f.get(k) for k in ("state", "to", "path", "error", "at")} if f else None

    def fresh_start(self, a):
        if not (a["tmux"] or a["term"]):
            return {"error": f"This agent runs in {a['where']}, which this app can't type into, so it can't be asked for a handoff note."}
        if a.get("manager") or a.get("signin") or not a.get("sid"):
            return {"error": "This one can't hand over."}
        f = self.fresh.get(a["sid"]) or {}
        if f.get("state") == "asked" and time.time() - f.get("at", 0) < FRESH_WAIT:
            return {"error": "It is already writing its handoff note."}
        try:
            HANDOFFS.mkdir(parents=True, exist_ok=True)
        except OSError:
            return {"error": "Couldn't make the folder for handoff notes."}
        slug = re.sub(r"[^a-z0-9]+", "-", a["title"].lower()).strip("-")[:40] or "agent"
        path = HANDOFFS / f"{slug}-{time.strftime('%Y-%m-%d-%H%M')}.md"
        ask = (f"Please write a handoff note for a new agent that will carry on this work in a fresh conversation (this one has got very long). "
               f"Write it to this file: {path}\n\nPut in it, in plain words:\n"
               "1. What the work is and who it is for.\n2. What is done, with the evidence (links, numbers, what was checked).\n"
               "3. What is still open, and the very next step.\n4. Decisions the user made, in his words where you have them.\n"
               "5. Key files, folders, branches, pull requests, tickets and links, written out in full.\n6. Anything to watch out for.\n\n"
               "Write only that file; don't change anything else. When it is written, reply with one line saying it is done.")
        r = self.act("queue" if a["group"] == "working" or self.queues.get(a["sid"]) else "send", {"pid": a["pid"], "text": ask})
        if r.get("error"):
            return r
        st = self.scan(a["sid"])
        with self.lock:
            model = str(st.get("model") or "")
        self.fresh[a["sid"]] = {"state": "asked", "path": str(path), "at": time.time(), "title": a["title"], "cwd": a["cwd"],
                                "account": a.get("account", "default"), "engine": a.get("engine") or "claude", "model": model, "to": ""}
        self.keep(FRESH, self.fresh)
        return {"ok": "Asked it to write a handoff note. A new agent starts from it as soon as it is written; this one stays open."}

    @staticmethod
    def next_name(title):
        m = re.match(r"^(.*?)(?:,? \(?part (\d+)\)?)$", title, re.I)
        base, n = (m.group(1), int(m.group(2))) if m else (title, 1)
        if len(base) > 48:
            base = base[:48].rsplit(" ", 1)[0].rstrip(",;:-–— ")
        return f"{base}, part {n + 1}"

    def fresh_step(self):
        """Start the new agent once a handoff note is written (whole, and no longer changing)."""
        for sid, f in list(self.fresh.items()):
            if f.get("state") != "asked":
                continue
            if time.time() - f.get("at", 0) > FRESH_WAIT:
                f.update(state="failed", error="It didn't write the handoff note in time. Nothing was started; ask it again when it is free.")
                self.keep(FRESH, self.fresh)
                continue
            p = Path(f["path"])
            try:
                stat = p.stat()
            except OSError:
                continue
            a = next((x for x in self.rows() if x["sid"] == sid), None)
            settled = time.time() - stat.st_mtime > (4 if a and a["group"] == "waiting" else 90)
            if stat.st_size < 200 or not settled:
                continue
            try:
                note = p.read_text()[:60000]
            except OSError:
                continue
            name = self.next_name(f.get("title") or "Carried on")
            words = (f"You are carrying on work that an earlier agent, “{f.get('title')}”, started. Its conversation got very long, so it wrote "
                     f"this handoff note for you. Read it, look at the files and links it names, then carry on from where it left off. "
                     f"Ask the user if anything in it is unclear.\n\nThe note, word for word (also saved at {p}):\n\n{note}")
            try:
                STARTS.mkdir(parents=True, exist_ok=True)
                first = STARTS / f"{int(time.time() * 1000)}.txt"
                first.write_text(words)
            except OSError:
                continue
            acc = self.account(f.get("account"))
            cwd = f.get("cwd") if os.path.isdir(f.get("cwd") or "") else str(self.v.WORKSHOP)
            extra = self.rules_flag(name, cwd, acc)
            if acc.get("engine") == "claude" and re.fullmatch(r"[\w.\[\]-]{3,80}", f.get("model") or ""):
                extra = (extra + " --model " + shlex.quote(f["model"])).strip()       # the same model the old one ran on
            problem = self.start(acc, name, cwd, prompt_file=first, extra=extra)
            self._rows = (0.0, [])
            f.update(state="failed", error="The new agent stopped straight away: " + problem) if problem else f.update(state="started", to=name, started=time.time())
            self.keep(FRESH, self.fresh)

    # -- is everything working? Checks that cost nothing: no model runs, nothing sent anywhere
    def health(self):
        if self._health[1] and time.time() - self._health[0] < 20:
            return self._health[1]
        out, v = [], self.v
        line = lambda key, state, what, fix="", act=None: out.append({"key": key, "state": state, "what": what, "fix": fix, "act": act})
        line("server", "good", "The agents server is running.")
        tmux_bin = shutil.which(v.TMUX[0]) or shutil.which(v.TMUX[0], path="/opt/homebrew/bin:/usr/local/bin")
        if not tmux_bin:
            line("tmux", "bad", "tmux, which holds this app's terminals, isn't installed.", "Install it with Homebrew: brew install tmux.")
        else:
            n = len([x for x in v.tmux("list-sessions", "-F", "#{session_name}").splitlines() if x])
            line("tmux", "good", f"The app's terminals are up: {n} open." if n else "The app's terminals start by themselves with the first agent.")
        used = {}
        for acc in self.accounts():
            used.setdefault(acc["engine"], []).append(acc)
            eng, si = self.engine(acc), self.signin.get(acc["id"])
            name = f"“{acc['name']}”" if len(self.accounts()) > 1 else "Your account"
            if not eng:
                line("acct:" + acc["id"], "bad", f"{name} needs the {acc['engine']} engine, which this app doesn't have.", "Remove it in Accounts, or update the app.")
            elif si is None:
                line("acct:" + acc["id"], "warn", f"{name} ({eng.LABEL}): not checked yet.", "It is checked a few seconds after the app starts. Look again in a moment.")
            elif si.get("in"):
                line("acct:" + acc["id"], "good", f"{name} ({eng.LABEL}) is signed in" + (f" as {si['who']}" if si.get("who") else "") + ".")
            else:
                line("acct:" + acc["id"], "bad", f"{name} ({eng.LABEL}) is not signed in, so its agents can't start.", "Sign it in from the Accounts tab.", {"tab": "accounts"})
        for e in ("claude", "codex", "gemini"):
            mod = engines.get(e)
            label = mod.LABEL if mod else e.capitalize()
            binary = str(getattr(mod, "BIN", "") or e) if mod else e
            there = (os.path.isabs(binary) and os.access(binary, os.X_OK)) or bool(shutil.which(binary) or shutil.which(binary, path=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin"))
            if there:
                line("cli:" + e, "good", f"{label}'s command-line tool is installed.")
            elif e in used or e == "claude":
                line("cli:" + e, "bad", f"{label}'s command-line tool isn't installed, so its agents can't start.", f"Install {label}'s command-line tool, then restart the app.")
            else:
                line("cli:" + e, "good", f"{label} isn't installed. No account uses it, so nothing is missing.")
        if not self.policy.get("phone", True):
            line("phone", "warn", "Phone alerts are switched off.", "Questions wait in the app until you look, even when you're away from the Mac.", {"do": "phone-reach"})
        else:
            row = self.phone_row()
            line("phone", "good", "Phone alerts are on, and the phone helper is running." if row else
                 "Phone alerts are on. The phone helper starts by itself the first time a question waits for you while you're away.")
        today = time.strftime("%Y-%m-%d")
        try:
            got = json.loads((DAILY / "latest.json").read_text())
            day = str(got.get("today") or "")
        except (OSError, ValueError):
            got, day = {}, ""
        if not (DAILY / "daily.py").exists():
            pass                                                 # this Mac has no daily checks set up: nothing to report
        elif day == today:
            line("daily", "good", "The daily checks ran this morning.")
        elif time.localtime().tm_hour < 6:
            line("daily", "good", "The daily checks run after 6 in the morning" + (f"; the last ones are from {day}." if day else "."))
        else:
            line("daily", "bad", "The daily checks didn't run today" + (f" (the last ones are from {day})." if day else "."),
                 "Look at the Manager tab for why; they run again when the app restarts after 6 am.")
        try:
            for raw in (DAILY / "latest.md").read_text().splitlines():
                if " is behind" in raw:
                    text = re.sub(r"\s*\[[^\]]+\]\([^)]+\)\s*$", "", raw.lstrip("-* ").strip())
                    line("behind:" + str(len(out)), "warn", text or raw, "Its data is late, so numbers from it stop early. Check that its daily job is running.")
        except OSError:
            pass
        try:
            age = time.time() - BRAIN_DB.stat().st_mtime
            if age < 3 * 3600:
                line("brain", "good", f"Your record of past answers was refreshed {self.words_ago(age)}.")
            else:
                line("brain", "warn" if age < 2 * 86400 else "bad", f"Your record of past answers was last refreshed {self.words_ago(age)}; it should refresh every 20 minutes.",
                     "Restart the app. If it stays old, its refresh job is failing.")
        except OSError:
            pass
        try:
            du = shutil.disk_usage(HOME)
            free, pct = du.free / 1e9, du.free / du.total * 100
            words = f"{free:.0f} GB free on this Mac ({pct:.0f}%)."
            state = "good" if free > 15 else "warn" if free > 5 else "bad"
            line("disk", state, {"good": "Disk space is fine: ", "warn": "Disk space is getting low: ", "bad": "The disk is nearly full: "}[state] + words,
                 "" if state == "good" else "Empty the Trash and delete large files you no longer need; agents stop working when the disk is full.")
        except OSError:
            pass
        rank = {"good": 0, "warn": 1, "bad": 2}
        res = {"at": time.time(), "checks": out, "worst": max((c["state"] for c in out), key=rank.get, default="good")}
        self._health = (time.time(), res)
        return res

    @staticmethod
    def words_ago(secs):
        m = int(secs // 60)
        return "just now" if m < 1 else f"{m} min ago" if m < 60 else f"{m // 60} h ago" if m < 48 * 60 else f"{m // 1440} days ago"

    def notify_mode(self, a):
        """What this agent may do to get his attention: "all", "decisions" (only when it asks him to decide), or "mute"."""
        return self.policy.get("notify", {}).get(a.get("title") or "", "all")

    def timer_noop(self, a):
        """It stopped after a turn that a timer started (a scheduled check), and said next to nothing ("skip"): not a stop that needs him."""
        if a["group"] != "waiting":
            return False
        st = self.scan(a["sid"])
        with self.lock:
            said = (st.get("said") or "").strip()
            return st.get("origin") == "scheduled" and len(said) <= 80 and "?" not in said

    def helper(self, a):
        """The app's own sessions (the manager's phone side) and test runs ("zz …"): never his to answer, never counted, not listed."""
        t = a.get("title") or ""
        if t in ("Manager", "Manager (phone)", PHONE_TITLE):
            return True
        return t.startswith("zz ") and not (MANAGE_ONLY and t.startswith(MANAGE_ONLY))

    def logged_ask(self, a):
        """The question an agent's conversation file says it is asking right now (Claude Code's question tool,
        in flight), shaped like a picker, or None. Used when its screen can't be read as a choice."""
        st = self.scan(a["sid"])
        with self.lock:
            if st.get("now") != "Asking you a question":
                return None
            qs = (st.get("ask") or {}).get("questions") or []
        q = qs[0] if qs else {}
        title = q.get("question") or "It is asking you a question on its screen"
        return {"title": title, "more": [x["question"] for x in qs[1:] if x.get("question")], "multi": bool(q.get("multi")), "tabs": None, "review": False, "log": True,
                "options": [{"n": i + 1, "label": o["label"], "about": o.get("about", ""), "on": None, "kind": "option"} for i, o in enumerate(q.get("options") or [])],
                "key": "log|" + "|".join([title] + [o["label"] for o in q.get("options") or []])[:300]}

    def asking_now(self, a):
        """The question on this agent's screen this moment (read off the screen, or else from its conversation file), or None."""
        return self.picker(a) or (self.logged_ask(a) if self.can(a, "questions") else None)

    def stopped_at(self, a):
        return time.time() - a["age"] / 1000

    def need(self, a, asks):
        """What this agent wants from the user, one word, the same everywhere in the app:
        decide (an open question in the thread, or a live question on its screen), look (it finished something he
        has not opened yet), idle (stopped, nothing new), working, or helper. asks: {sid: open ask message}."""
        if self.helper(a):
            return "helper"
        mode = self.notify_mode(a)
        if mode == "mute" or a.get("signin"):
            return "working" if a["group"] == "working" else "idle"
        live = self.asking_now(a)
        if a["sid"] in asks or (live and not self.dismissed(a["sid"], live["key"])):
            return "decide"
        if a["group"] == "working":
            return "working"
        if mode == "decisions" or self.timer_noop(a):
            return "idle"
        seen = self.policy.get("seen", {}).get(a["sid"], 0)
        report = next((m for m in reversed(self.thread) if m.get("sid") == a["sid"] and m.get("kind") == "report" and m.get("state") == "open"), None)
        if report:                      # its report card is in the thread: new to him until he opens the agent, reads it, or answers or clears it
            return "look" if seen < report["at"] else "idle"
        c, got = self.cards.get(a["sid"]) or {}, self.last_reply(a["sid"])
        if not got or (c.get("key") == got[0] and c.get("state") == "ready" and c.get("finished") is False):
            return "idle"               # only acknowledged or restated something: nothing new to look at
        return "look" if seen < self.stopped_at(a) - 2 else "idle"

    def dismissed(self, sid, key):
        return any(m.get("sid") == sid and m.get("kind") == "ask" and m.get("state") == "dismissed" and (m.get("card") or {}).get("key") == key for m in self.thread[-200:])

    def needs_now(self, rows=None):
        """({sid: need}, the summary every tab shows). Computed here once, so the header, the Focus rail, the Wall,
        the Dock badge and the brief can never disagree."""
        rows = self.rows() if rows is None else rows
        asks = {m.get("sid"): m for m in self.thread if m.get("kind") == "ask" and m.get("state") == "open"}
        each = {a["sid"]: self.need(a, asks) for a in rows}
        who = lambda n: [a["title"] for a in rows if each[a["sid"]] == n]
        out = {k: who(k) for k in ("decide", "look")}
        out.update(idle=len(who("idle")), working=len(who("working")))
        parts = [f"{len(out['decide'])} need{'s' if len(out['decide']) == 1 else ''} your decision" if out["decide"] else "Nothing needs your decision",
                 f"{len(out['look'])} finished, look when you can" if out["look"] else "", f"{out['idle']} idle" if out["idle"] else "", f"{out['working']} working" if out["working"] else ""]
        out["line"] = " · ".join(p for p in parts if p)
        return each, out

    def mark_seen(self, sid):
        """He has looked at what this agent last did (opened it, read its reply, or answered or cleared its line)."""
        if not sid:
            return
        seen = dict(self.policy.get("seen", {}))
        seen[sid] = time.time()
        live = {a["sid"] for a in self.rows()}
        self.policy["seen"] = {k: v for k, v in sorted(seen.items(), key=lambda kv: -kv[1]) if k in live or time.time() - v < 7 * 86400}
        self.keep(POLICY, self.policy)

    def manages(self, a):
        if self.notify_mode(a) == "mute" or a.get("signin"):
            return False
        if a["sid"] in self.policy.get("left", []):         # continued in this app from a copy: the original is no longer the one to manage
            return False
        return a["title"] not in ("Manager", PHONE_TITLE) and (a["title"].startswith(MANAGE_ONLY) if MANAGE_ONLY else not a["title"].startswith("zz "))

    def carry_over(self):
        for a in self.rows():
            c, got = self.cards.get(a["sid"]) or {}, self.last_reply(a["sid"])
            if self.manages(a) and a["group"] == "waiting" and got and c.get("key") == got[0] and c.get("state") == "ready" and c.get("needs"):
                self.tell("ask", c.get("did", ""), a, full=got[2], card={"needs": c["needs"], "look": c.get("look", "")}, state="open", stop_kind=c.get("kind", "other"), guess=c.get("guess"))

    def brain_loop(self):
        """Read conversations that changed into the library every 20 minutes (a few seconds, no model)."""
        while BRAIN_REFRESH:
            try:
                if (BRAIN / "build.py").exists():
                    subprocess.run([sys.executable, str(BRAIN / "build.py")], capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as e:
                print(f"brain: refresh failed: {e!r}", flush=True)
            time.sleep(1200)

    def desk_loop(self):
        time.sleep(6)
        try:
            if not self.thread:
                self.carry_over()
            if "seen" not in self.policy:       # first run with "finished, look when you can": what is stopped now counts as already seen
                self.policy["seen"] = {a["sid"]: time.time() for a in self.rows() if a["sid"] and a["group"] == "waiting"}
                self.keep(POLICY, self.policy)
        except Exception as e:
            print(f"desk: {e!r}", flush=True)
        gone = {}                                   # open live question -> how many looks in a row it was not on screen
        while True:
            time.sleep(4)
            try:
                self.brief_if_new_day()
                self.checks_if_new_day()
                rows = self.rows()
                live = {a["sid"]: a for a in rows}
                changed = False
                for m in self.thread:               # a question that was answered in the agent itself, or whose agent has gone
                    if m.get("kind") in ("ask", "report") and m.get("state") == "open":
                        a = live.get(m.get("sid"))
                        if a and self.asking_now(a):            # a question still on its screen is never dropped: it stays until it is answered or he clears it
                            gone.pop(m["id"], None)
                            continue
                        if a and m.get("card", {}).get("picker") and a["group"] == "waiting" and not m.get("answer"):
                            gone[m["id"]] = gone.get(m["id"], 0) + 1
                            if gone[m["id"]] < 3:               # a screen caught mid-redraw reads as no question: look twice more before calling it answered
                                continue
                        if not a or m.get("card", {}).get("picker") or a["group"] == "working":
                            gone.pop(m["id"], None)
                            m["state"], changed = ("passed" if not a or not m.get("card", {}).get("picker") else "answered"), True
                if changed:
                    self.keep(THREAD, self.thread)
                back = [a["sid"] for a in rows if a["sid"] in self.policy.get("left", []) and a["group"] == "working"]
                if back:                            # he carried on in the old tab after all: it is a live agent again
                    self.policy["left"] = [x for x in self.policy["left"] if x not in back]
                    self.keep(POLICY, self.policy)
                for a in rows:
                    if not self.manages(a):
                        continue
                    ask = self.asking_now(a)
                    if ask:
                        self.ask_shown(a, ask)
                        continue
                    if a["group"] != "waiting" or a["age"] < 4000 or self.timer_noop(a):
                        continue
                    got = self.last_reply(a["sid"])
                    if got and self.cards.get(a["sid"], {}).get("key") != got[0]:
                        self.desk_card(a, *got)
            except Exception as e:
                print(f"desk: {e!r}", flush=True)

    # -- spend: what everything on this Mac has spent today, and telling him when it runs hot
    def spend_cfg(self):
        c = self.policy.get("spend") or {}
        return {"limit": c.get("limit"), "warn": c.get("warn", True), "hot": c.get("hot", 100.0) if "hot" in c else 100.0}

    def spend_name(self, key, st, live, past):
        """Who a session is, for the spend list: an open agent, a closed conversation, or runs with no window."""
        acct, sid = key
        if sid == "manager":
            return {"title": "The manager's reads", "group": "manager"}
        a = live.get(sid)
        if a:
            return {"title": a["title"], "pid": a["pid"], "sid": sid, "open": True}
        if st.get("headless"):
            where = self.v.place(st["cwd"]) if st.get("cwd") else ""
            return {"title": "Background runs" + (f" in {where}" if where else ""), "group": ("headless", where)}
        e = past.get(sid)
        if e:
            first = " ".join(re.sub(r"<[^>]{1,80}>", " ", e.get("first") or "").split())
            return {"title": e.get("title") or first[:70] or "A closed conversation", "sid": sid}
        return {"title": "A closed conversation", "sid": sid}

    def spend_step(self):
        accs = self.accounts()
        self.tally.scan(accs)
        sess = self.tally.sessions()
        if self.reads.get("day") == time.strftime("%Y-%m-%d") and self.reads.get("cost"):       # kept across restarts; the tally only since this start
            m = sess.setdefault((self.manager_account()["id"], "manager"), spend.blank("claude"))
            m["today"] = max(m["today"], float(self.reads["cost"]))
        rows = self.rows()
        live = {a["sid"]: a for a in rows if a["sid"]}
        past = {e["sid"]: e for e in self.past}
        shown = [x for x in self.accounts_view(rows) if x["installed"]]
        view = spend.summarize(sess, lambda k, st: self.spend_name(k, st, live, past), shown)
        view["reads"] = dict(self.reads)
        self.spend_sid = {sid: round(st["today"], 2) for (_, sid), st in sess.items() if st["engine"] == "claude"}
        view["took"] = round(self.tally.took, 2)
        self.spend_view = view
        told = self.policy.get("spend_told") or {}
        today = time.strftime("%Y-%m-%d")
        keys = set(told.get("keys", [])) if told.get("day") == today else set()
        before = set(keys)
        for alert in spend.check(view, self.spend_cfg(), keys, only=MANAGE_ONLY):
            self.spend_alert(alert, live)
        if keys != before:
            self.policy["spend_told"] = {"day": today, "keys": sorted(keys)}
            self.keep(POLICY, self.policy)

    def spend_alert(self, alert, live):
        """Tell him once: a line in the thread (the page shows it and makes the Mac notification), and his phone if
        he is away and has "Alert my phone" on. Nothing here stops, pauses or closes an agent."""
        agents = [{"sid": sid, "title": live[sid]["title"]} for sid in alert["sids"] if sid in live]
        self.tell("spend", alert["text"], level=alert["level"], agents=agents, push=alert["push"])
        print(f"spend: {alert['key']}: {alert['text']}", flush=True)
        if self.policy.get("phone", True) and time.time() - self.focused_at > PHONE_AWAY:
            text = f"[Agents app] spend alert. Nothing to answer.\n{alert['text']}\nPush line: {alert['push']}"
            if not SPEND_PHONE:
                return print(f"spend: phone (test copy, not sent): {alert['push']}", flush=True)
            threading.Thread(target=self.phone_say, args=(text,), daemon=True).start()

    def phone_say(self, text):
        """Put one line from the app in front of him on his phone (the same session the questions go to)."""
        with self.phone_lock:
            row = self.phone_session()
            if not row:
                return print("phone: could not reach its session; the spend alert stays in the app", flush=True)
            r = self.act("queue" if row["group"] == "working" else "send", {"pid": row["pid"], "text": text})
            print(f"phone: {'sent' if 'error' not in r else 'could not send'} a spend alert" + (f": {r.get('error')}" if "error" in r else ""), flush=True)

    def spend_loop(self):
        """Keep today's spend current: every few seconds, read only what was added to the conversation files."""
        time.sleep(3)
        while True:
            try:
                self.spend_step()
            except Exception as e:
                print(f"spend: {e!r}", flush=True)
            time.sleep(SPEND_EVERY)

    def queue_loop(self):
        while True:
            try:
                self.queue_step()
            except Exception as e:
                print(f"queue: {e!r}", flush=True)
            try:
                if self.fresh:
                    self.fresh_step()
            except Exception as e:
                print(f"fresh: {e!r}", flush=True)
            time.sleep(2)

    # -- miniature terminals for the wall
    def screens(self):
        with self.lock:
            if time.time() - self._screens[0] < 1.5:
                return self._screens[1]
        v, out = self.v, {}
        sizes = {}
        for line in v.tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_width}\t#{pane_height}").splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                sizes[parts[0]] = (int(parts[1]), int(parts[2]))
        for a in self.rows():
            name = a["tmux"]
            if not name or name not in sizes:
                continue
            try:
                p = subprocess.run(v.TMUX + ["capture-pane", "-p", "-e", "-t", f"={name}:"], capture_output=True, timeout=5,
                                   env=v.clean_env())
            except (OSError, subprocess.SubprocessError):
                continue
            if p.returncode == 0:
                out[str(a["pid"])] = {"cols": sizes[name][0], "rows": sizes[name][1],
                                      "text": p.stdout.decode("utf-8", "replace").rstrip("\n")}
        with self.lock:
            self._screens = (time.time(), out)
        return out

    def listening(self, port):
        hit = self._ports.get(port)
        if hit and time.time() - hit[0] < 10:
            return hit[1]
        s = socket.socket()
        s.settimeout(0.2)
        try:
            ok = s.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            ok = False
        finally:
            s.close()
        self._ports[port] = (time.time(), ok)
        return ok

    # -- what the page asks for
    @staticmethod
    def verdict(rec):
        if not rec:
            return ""
        if not rec.get("current"):
            return "stale"
        if rec.get("skipped"):
            return "skipped"
        return "ready" if rec.get("ready", True) else "notready"

    SPIN = re.compile(r"^\s*[^\w\s]\s+([A-Z][\w-]*)…\s*\(([^)]*)\)")

    def spin(self, a):
        """What a working agent's terminal says it is doing this second: Claude Code's own status line,
        e.g. "Flowing… (53s · ↓ 4.4k tokens · thinking more with high effort)". Nothing is written to its
        conversation while it thinks, so this is the only live sign of it. None if it has no terminal here."""
        if not a["tmux"] or a["group"] != "working":
            return None
        hit = self._spin.get(a["pid"])
        if hit and time.time() - hit[0] < 1.5:
            return hit[1]
        out = None
        for line in reversed(self.screen(a)[-16:]):
            m = self.SPIN.match(line)
            if m:
                out = {"verb": m.group(1), "parts": [x.strip() for x in m.group(2).split("·") if x.strip()][:4]}
                break
        if len(self._spin) > 200:
            self._spin.clear()
        self._spin[a["pid"]] = (time.time(), out)
        return out

    OPT = re.compile(r"^\s*(❯\s*)?(\d+)\.\s+(?:\[(.)\]\s+)?(.+?)\s*$")

    def screen(self, a):
        """The lines on an agent's terminal right now (read at most every 1.5 s)."""
        hit = self._spin.get(("s", a["pid"]))
        if hit and time.time() - hit[0] < 1.5:
            return hit[1]
        lines = [l.rstrip() for l in self.v.tmux("capture-pane", "-p", "-t", f"={a['tmux']}:").splitlines()]
        while lines and not lines[-1]:
            lines.pop()
        if len(self._spin) > 400:
            self._spin.clear()
        self._spin[("s", a["pid"])] = (time.time(), lines)
        return lines

    def picker(self, a):
        """A numbered choice Claude Code is showing in an agent's terminal (a question it is asking, the
        review of your answers, a permission prompt), read off the screen: its conversation file can lag a
        minute behind. None if there isn't one. Only the step on screen is known; the next appears once this
        one is answered."""
        if not a["tmux"] or not self.can(a, "questions"):
            return None
        return self.read_picker(self.screen(a))

    PREVIEW = re.compile(r"\s{2,}[┌│└├]")      # a question whose options carry a preview draws it in a box to the right of them
    EXTRA = re.compile(r"^\s*(Chat about this|Type something\.?|Notes: press n to add notes)\s*$")     # unnumbered lines under the options in that layout

    def read_picker(self, lines):
        """The choice on a terminal screen (see picker), from its lines. A preview drawn beside the options is
        cut off first, so the options and the question read the same with or without one."""
        lines = [self.PREVIEW.split(l, 1)[0].rstrip() for l in lines]
        lines = ["" if self.EXTRA.match(l) else re.sub(r"^│\s?", "", l) for l in lines]
        while lines and not lines[-1].strip():
            lines.pop()
        foot = next((i for i in range(len(lines) - 1, max(-1, len(lines) - 7), -1) if "esc to cancel" in lines[i].lower()), -1)      # the footer, a line or a few above the bottom ("Esc", and from Claude Code 2.1.35x "esc")
        end = foot if foot >= 0 else len(lines)
        rule = lambda l: not l.strip() or l.lstrip().startswith(("─", "▔", "╌"))
        opts, i = [], end - 1
        while i >= 0:           # walk up over the options, their indented descriptions, and any blank or ruled lines between
            m = self.OPT.match(lines[i])
            if m:
                opts.append({"n": int(m.group(2)), "label": m.group(4), "about": "", "on": None if m.group(3) is None else m.group(3) != " "})
            elif not (rule(lines[i]) or lines[i].startswith("   ")):
                break
            i -= 1
        opts.reverse()
        top = i
        while opts and opts[0]["n"] != 1:       # a numbered list in the text above is not part of it
            opts.pop(0)
        if len(opts) < 2 or [o["n"] for o in opts] != list(range(1, len(opts) + 1)):
            return None
        first = next(k for k in range(top + 1, end) if (self.OPT.match(lines[k]) or [None, None, "0"])[2] == "1")
        review = any("Review your answers" in l for l in lines[max(0, first - 12):first])
        if foot < 0 and not review:
            return None
        cur = None
        for k in range(first, end):             # descriptions: the indented lines under each option
            m = self.OPT.match(lines[k])
            if m:
                cur = next((o for o in opts if o["n"] == int(m.group(2))), None)
            elif cur and not rule(lines[k]) and lines[k].strip() != "Submit":
                cur["about"] = (cur["about"] + " " + lines[k].strip()).strip()[:300]
        title, tabs, j = [], None, first - 1
        while j >= 0 and rule(lines[j]):
            j -= 1
        while j >= 0 and not rule(lines[j]) and not lines[j].startswith(("❯ ", "⏺")) and len(title) < 10:
            if lines[j].lstrip().startswith("←"):
                tabs = [{"label": t[1:].strip(), "done": t[0] == "☒"} for t in re.split(r"\s{2,}", lines[j].strip("←→ ").strip()) if t[:1] in "☐☒"]
                break
            title.append(lines[j].strip())
            j -= 1
        if tabs is None:
            while j >= 0 and rule(lines[j]):
                j -= 1
            if j >= 0 and lines[j].lstrip().startswith("←"):
                tabs = [{"label": t[1:].strip(), "done": t[0] == "☒"} for t in re.split(r"\s{2,}", lines[j].strip("←→ ").strip()) if t[:1] in "☐☒"]
        title.reverse()
        for o in opts:
            low = o["label"].lower()
            o["kind"] = "type" if low.startswith("type something") else "chat" if low.startswith("chat about this") else "option"
        if review:
            title = ["Review your answers"] + [t for t in title if "Review your answers" not in t]
        return {"title": title[0] if title else "It is asking you to choose", "more": title[1:], "options": opts, "multi": any(o["on"] is not None for o in opts),
                "tabs": tabs, "review": review, "key": "|".join([title[0] if title else ""] + [o["label"] for o in opts])[:300]}

    @staticmethod
    def same_page(url):
        return url.split("#")[0].split("?")[0].rstrip("/")

    def link_owners(self, rows):
        """Which agent first wrote each link: {page: (when, session id)}. An agent that only repeats a link from
        another agent's report (the manager relaying it, one agent quoting another) is not the one working on it."""
        first = {}
        for b in rows:
            st = self._scan.get(b["sid"]) if b["sid"] else None
            if not st:
                continue
            with self.lock:
                got = [(self.same_page(l["url"]), l.get("first") or l.get("at") or 0) for l in st["links"].values()]
            for k, at in got:
                if k not in first or at < first[k][0]:
                    first[k] = (at, b["sid"])
        return first

    def own_links(self, a, links, owners):
        """The links that are this agent's own work. The app's own helper sessions own none: they only pass reports on."""
        if a.get("tmux") and a["title"] in HELPER_TITLES + (PHONE_TITLE,):
            return []
        return [l for l in links if owners.get(self.same_page(l["url"]), (0, a["sid"]))[1] == a["sid"]]

    def look_of(self, a, st, h, owners):
        """The page or picture this agent is working on now, for its card on the Wall: its newest own page (a local
        server, a pod, a published page) or the newest picture or mockup it wrote. None when it has neither."""
        with self.lock:
            links = list(st["links"].values())
        best = None
        for l in self.own_links(a, links, owners):
            if l["kind"] in ("local", "preview", "artifact") and (not best or (l.get("at") or 0) > best["at"]):
                best = {"kind": "web", "url": l["url"], "at": l.get("at") or 0, "title": l.get("label") or l["url"]}
        for f in h.get("files", []):
            if f.get("kind") in ("image", "page") and "/.claude/projects/" not in f["path"] and (f.get("stamp") or 0) / 1000 > (best or {}).get("at", 0):
                best = {"kind": f["kind"], "path": f["path"], "stamp": f.get("stamp") or 0, "at": (f.get("stamp") or 0) / 1000, "title": f.get("name") or ""}
        if best and best["kind"] == "web" and urllib.parse.urlsplit(best["url"]).hostname in ("127.0.0.1", "localhost", "0.0.0.0"):
            try:
                port = urllib.parse.urlsplit(best["url"]).port
            except ValueError:
                port = None
            if not port or not self.listening(port):
                best = None                  # a local page that is not running would only picture an error
        if best:                             # a picture the manager already took of it: shown as is, no new run
            shot = next((m["shot"] for m in reversed(self.thread) if m.get("sid") == a["sid"] and (m.get("shot") or {}).get("ok") and m["shot"].get("top")
                         and (best["kind"] != "web" or self.same_page(m["shot"].get("url", "")) == self.same_page(best["url"]))), None)
            if shot:
                best["shot"] = shot["top"]
        return best

    def row(self, a, owners=None):
        h = self.heavy.get(a["pid"], {})
        st = self.scan(a["sid"])
        change, team = h.get("change") or {}, h.get("team") or {}
        vit = self.vitals(a)
        ask = self.picker(a)
        return {
            "pid": a["pid"], "sid": a["sid"], "title": a["title"], "group": a["group"], "label": a["label"], "age": a["age"], "bg": bool(a.get("bg")),
            "folder": h.get("workdir") or a["cwd"] or "",
            "place": self.v.place(h.get("workdir") or a["cwd"]), "where": a["where"],
            "notify": self.notify_mode(a), "hush": "muted" if self.notify_mode(a) == "mute" else "timer" if self.timer_noop(a) else "",
            "off": a["sid"] in self.policy.get("off", []), "left": a["sid"] in self.policy.get("left", []), "manager": bool(a["tmux"]) and a["title"] in ("Manager", PHONE_TITLE),
            "tmux": a["tmux"], "jump": bool(a["dev"]), "type": bool(a["term"] or a["tmux"]),
            "movable": not a["tmux"] and a["where"] != "VS Code",
            "here": bool(a["term"]) and not a["tmux"] and a["term"] == self.focused(),
            "snippet": st["said"][:400], "asked": clean_line(st["asked"])[:240], "now": st["now"] if a["group"] == "working" else "",
            "pulse": self.pulse(st), "cost": vit["cost"], "ctx": vit["ctx_pct"], "model": vit["model"], "today": self.spend_sid.get(a["sid"]),
            "helpers": len(team.get("running", [])), "helpers_all": team.get("total", 0), "code": self.in_code(a),
            "pr": (h.get("pr") or {}).get("text", ""), "ready": self.verdict(h.get("ready")), "size": change.get("size", ""),
            "nfiles": len(h.get("files", [])), "nlinks": len(st["links"]),
            "asking": st["now"] == "Asking you a question" or bool(ask),
            "ask": ask, "spin": self.spin(a), "question": (ask or (self.logged_ask(a) if self.can(a, "questions") else None)),
            "quiet": max(0, time.time() - self.transcript_mtime(a["sid"])) if a["group"] == "working" and self.transcript_mtime(a["sid"]) else 0,
            "queue": list(self.queues.get(a["sid"], [])), "asides": self.asides.get(a["sid"], [])[-3:], "queue_mode": self.mode_of(a["sid"]), "queue_note": self.qnote.get(a["sid"], "") if self.queues.get(a["sid"]) else "",
            "rev": f"{self.transcript_mtime(a['sid'])}:{h.get('at', 0):.0f}",
            "account": a.get("account", "default"), "plan": a.get("plan", ""), "signin": bool(a.get("signin")),
            "features": sorted(engines.get(a.get("engine")).FEATURES) if engines.get(a.get("engine")) else [],
            "look": self.look_of(a, st, h, owners if owners is not None else self.link_owners(self.rows())),
            "test": is_test(a["title"], a["cwd"]), "renamed": a["sid"] in self.names,
            "fresh": self.fresh_view(a["sid"]),
        }

    def state(self, typing="", here=False):
        t0 = self.seen = time.time()
        if here:
            self.focused_at = t0
        if typing:
            self.typing = (typing[:80], t0)
        agents = self.rows()
        t1 = time.time()
        owners = self.link_owners(agents)
        rows = [self.row(a, owners) for a in agents]
        each, needs = self.needs_now(agents)
        projects = {}
        for r, a in zip(rows, agents):
            r["need"], r["helper"] = each.get(a["sid"], "idle"), each.get(a["sid"]) == "helper"
            r["project"] = "" if r["helper"] else self.project_of(a)
            if r["project"] and r["project"] not in projects:
                projects[r["project"]] = self.card_meta(r["project"])
        if time.time() - t0 > 2:       # it should take a fraction of a second; say where the time went
            print(f"slow refresh: {time.time() - t0:.1f}s (listing agents {t1 - t0:.1f}s, reading them {time.time() - t1:.1f}s)", flush=True)
        failed = [{"key": f"{f['name']}:{int(f['at'])}", "title": f["title"], "text": f["text"]}
                  for f in self.failed if not f["told"] and time.time() - f["at"] < 900]
        return {"agents": rows, "at": time.time(), "ghostty_blocked": bool(self.ghostty and self.ghostty.blocked), "failed": failed,
                "windows": self.windows, "home": HOME, "cards": self.cards, "handled": self.handled[-12:], "orders": self.orders(),
                "thread": self.thread[-120:], "thinking": self.thinking, "needs": needs, "projects": {k: v for k, v in projects.items() if v},
                "reading": [x["title"] for x in agents if (self.cards.get(x["sid"]) or {}).get("state") == "reading" and time.time() - self.cards[x["sid"]].get("at", 0) < 260], "slack": bool(self.policy.get("slack", True)), "hook": bool(self.policy.get("slack_hook")), "phone": bool(self.policy.get("phone", True)), "auto": bool(self.policy.get("auto", False)), "kinds": self.kinds, "auto_kinds": list(self.policy.get("auto_kinds", [])),
                "never_auto": sorted(NEVER_AUTO), "earn": [EARN_N, EARN_RATE], "rules": bool(self.policy.get("rules", True)) and RULES.exists(), "code_mode": bool(self.policy.get("code", False)), "score": dict(self.score), "reads": dict(self.reads), "guess_score": scoring.tally(self.guesses),
                "ideas": list(self.ideas)[-100:], "watch": {"rules": self.watch["rules"], "running": self.watching, "start": bool(self.policy.get("start"))},
                "spent": round(sum(r["cost"] or 0 for r in rows), 2), "helpers": sum(r["helpers"] for r in rows),
                "spend": self.spend_view, "spend_cfg": self.spend_cfg(),
                "accounts": self.accounts_view(agents), "manager_account": self.manager_account()["id"],
                "engines": [{"name": n, "label": engines.get(n).LABEL, "copy": list(engines.get(n).COPY)} for n in engines.names()], **self.inbox_state()}

    def sent_picture(self, pid, uuid, i):
        """A picture he sent an agent, read back out of its conversation file for the conversation view."""
        a = next((x for x in self.rows() if x["pid"] == pid), None)
        if not a or not re.fullmatch(r"[0-9a-f-]{36}", uuid or "") or not str(i).isdigit() or (a.get("engine") or "claude") != "claude":
            return None
        path = self.transcript_path(a["sid"])
        if not path:
            return None
        from engines import claude as cl
        return cl.picture(path, uuid, min(int(i), 50))

    def agent(self, pid, detail=False, far=30):
        a = next((x for x in self.rows() if x["pid"] == pid), None)
        if not a:
            return None
        h = self.heavy.get(pid) or self.refresh(a)
        st = self.scan(a["sid"])
        with self.lock:
            turns = list(st["turns"])[-max(5, min(60, far)):]
            if st["cur"] and (st["cur"]["text"] or st["cur"]["steps"]):
                turns.append(dict(st["cur"], live=a["group"] == "working"))
            # Copies made here, while nothing else is writing to them. Steps go out only if asked for, and
            # their results only for the last few replies (the rest would be megabytes on every refresh).
            full = {t["id"] for t in [t for t in turns if t.get("role") == "agent"][-3:]}
            lean = []
            for t in turns:
                if t.get("role") == "agent":
                    t = {k: v for k, v in t.items() if k not in ("open", "events")} | (
                        # Without the steps, still the parts he always sees: its questions to him and his
                        # answers, the helpers it started, and what he said while it worked.
                        ({"events": [{k: (v[:200] if k == "cmd" else v[:2000] if k == "out" else v) for k, v in ev.items()} | ({"fin": True} if "out" in ev else {})
                                     for ev in t.get("events") or [] if ev.get("k") in ("you", "done") or ev.get("name") in ("AskUserQuestion", "Agent", "Task", "Workflow")],
                          "loud": True} if not detail else {}) if not detail or "events" not in t else
                        {"events": [dict(ev) for ev in t["events"]] if t["id"] in full else
                                   [{k: (v[:200] if k == "cmd" else v) for k, v in ev.items() if k != "out" or ev.get("name") == "AskUserQuestion"} | ({"fin": True} if "out" in ev else {}) for ev in t["events"]]})
                lean.append(t)
            turns = lean
            team = h.get("team") or {}
            crew = team.get("running", []) + team.get("recent", [])
            by_tool = {}
            for x in crew:
                if x.get("tool"):
                    by_tool.setdefault(x["tool"], []).append(x)
            for t in turns:                 # each helper step learns how its helper (or its team) is doing right now
                for ev in t.get("events") or []:
                    if ev.get("k") != "tool" or ev.get("name") not in ("Agent", "Task", "Workflow"):
                        continue
                    xs = by_tool.get(ev.get("id")) or []
                    if ev.get("name") == "Workflow":
                        xs = xs or [x for x in crew if x.get("team") and x.get("started", 0) >= (ev.get("at") or 0) - 5]
                        if xs:
                            ev["crew"] = [{k: x.get(k) for k in ("state", "doing", "what", "for")} for x in sorted(xs, key=lambda x: x.get("started", 0))][:30]
                    elif xs:
                        ev["h"] = {k: xs[0].get(k) for k in ("state", "doing", "for", "model", "type")}
            links = list(reversed(st["links"].values()))[:60]
            pulse = sorted(st["pulse"].items())
        links = self.own_links(a, links, self.link_owners(self.rows()))       # never another agent's page
        for l in links:
            if l["kind"] == "local":
                try:
                    port = urllib.parse.urlsplit(l["url"]).port
                except ValueError:              # "http://localhost:$PORT": not a number
                    port = None
                l["up"] = self.listening(port) if port else None
        out = self.row(a)
        out["need"] = self.needs_now()[0].get(a["sid"], "idle")
        out.update(said=st["said"], cwd=a["cwd"].replace(HOME, "~"), workdir=h["workdir"].replace(HOME, "~"),
                   change=h.get("change"), prUrl=(h.get("pr") or {}).get("url", ""), report=h.get("ready"),
                   files=[] if a.get("tmux") and a["title"] in HELPER_TITLES + (PHONE_TITLE,) else h["files"], turns=turns, links=links, series=pulse, team=h.get("team") or self.team(a["sid"]),
                   vitals=self.vitals(a), asked=st["asked"], asked_at=st["asked_at"])
        return out

    def brief(self, since):
        """What happened since a moment in time: who finished, what they made, who is still going, and PRs."""
        now, out = time.time(), []
        for a in self.rows():
            st, h = self.scan(a["sid"]), self.heavy.get(a["pid"], {})
            changed = now - a["age"] / 1000
            made = []
            for f in h.get("files", []):
                if f.get("kind") in VISUAL and (f.get("stamp") or 0) / 1000 > since and not any(f["path"].startswith(acc["home"] + "/projects/") for acc in self.accounts()) and "/.claude/projects/" not in f["path"]:
                    made.append({"key": "f:" + f["path"], "title": f["name"], "at": f["stamp"] / 1000})
            with self.lock:
                links = list(st["links"].values())
            for l in links:
                if l["kind"] in WEB_KINDS and (l.get("at") or 0) > since:
                    made.append({"key": "u:" + l["url"], "title": l["label"], "at": l["at"]})
            made.sort(key=lambda m: -m["at"])
            pr = h.get("pr") or {}
            out.append({"pid": a["pid"], "title": a["title"], "group": a["group"], "age": a["age"],
                        "finished": a["group"] == "waiting" and changed > since, "asking": st["now"] == "Asking you a question",
                        "reply": st["said"][:600], "now": st["now"] if a["group"] == "working" else "",
                        "made": made[:4], "made_n": len(made), "pr": pr.get("text", ""), "pr_url": pr.get("url", ""),
                        "ready": self.verdict(h.get("ready")), "queue": len(self.queues.get(a["sid"], []))})
        return {"since": since, "now": now, "agents": out}

    def folders(self):
        w = self.v.WORKSHOP
        out = [{"path": str(w), "name": w.name, "note": "everything"}]
        try:
            subs = sorted((p for p in w.iterdir() if p.is_dir() and not p.name.startswith(".")),
                          key=lambda p: (not (p / ".git").exists(), -p.stat().st_mtime))
        except OSError:
            subs = []
        return out + [{"path": str(p), "name": p.name, "note": "code repo" if (p / ".git").exists() else ""}
                      for p in subs]

    def may_show(self, path):
        """A file the page may show: one a live agent wrote, or something beside a page it wrote
        (that page's own images, styles and scripts). Never anything that looks like a secret."""
        path = os.path.realpath(path)
        # Its own files live under the home folder; screenshots it takes usually land in Claude's scratch folder.
        if SECRET.search(path) or not os.path.isfile(path) or not path.startswith((HOME + "/", f"/private/tmp/claude-{os.getuid()}/")):
            return False
        wrote = {os.path.realpath(f["path"]) for h in list(self.heavy.values()) for f in h.get("files", [])}
        if path in wrote:
            return True
        hidden = not path.startswith(HOME + "/") or any(part.startswith(".") for part in path[len(HOME):].split("/"))
        return not hidden and any(w.lower().endswith((".html", ".htm")) and path.startswith(os.path.dirname(w) + "/")
                                  for w in wrote)

    # -- accounts, as the page shows and changes them
    def accounts_view(self, rows):
        accs, mgr = self.accounts(), self.manager_account()["id"]
        out = []
        for acc in accs:
            eng = self.engine(acc)
            out.append({"id": acc["id"], "name": acc["name"], "engine": acc["engine"], "label": eng.LABEL if eng else acc["engine"],
                        "installed": bool(eng), "home": accounts.tilde(acc["home"]), "default": acc["id"] == "default",
                        "signin": self.signin.get(acc["id"]), "agents": sum(1 for a in rows if a.get("account") == acc["id"] and not a.get("signin")),
                        "manager": acc["id"] == mgr, "can_manage": bool(eng) and "manager" in eng.FEATURES,
                        "signing": any(a.get("signin") and a.get("account") == acc["id"] for a in rows)})
        return out

    def check_signins(self, only=None):
        """Ask each account's engine whether it is signed in (a subprocess each, so never in a request)."""
        for acc in self.accounts():
            eng = self.engine(acc)
            if not eng or (only and acc["id"] != only):
                continue
            try:
                got = eng.signed_in(acc)
            except Exception as e:
                print(f"accounts: sign-in check for {acc['name']}: {e!r}", flush=True)
                got = None
            if got is not None:
                self.signin[acc["id"]] = dict(got, at=time.time())

    def account_loop(self):
        """Keep each account's sign-in state current: once at start, then every five minutes when there is more
        than one account, and every ten seconds while a sign-in terminal is open."""
        last = 0.0
        while True:
            if not last or (len(self.accounts()) > 1 and time.time() - last > 300) or (self.signins and time.time() - last > 10):
                last = time.time()
                try:
                    self.check_signins()
                except Exception as e:
                    print(f"accounts: {e!r}", flush=True)
            time.sleep(5)

    def account_act(self, what, body):
        with self.qlock:
            data = accounts.load(ACCOUNTS)
            accs = data["accounts"]
            acc = next((x for x in accs if x["id"] == body.get("id")), None)
            if what == "add":
                name = " ".join(str(body.get("name") or "").split())[:60]
                if not name:
                    return {"error": "Give the account a name, like “Work” or “Personal”."}
                if any(x["name"].lower() == name.lower() for x in accs):
                    return {"error": "There is already an account with that name."}
                engine = str(body.get("engine") or "claude")
                eng = engines.get(engine)
                if not eng:
                    return {"error": f"This app has no “{engine}” engine installed."}
                aid = accounts.slug(name, {x["id"] for x in accs} | {"default"})
                home = accounts.FOLDERS / aid
                if eng.FIRST_AT_DEFAULT and eng.DEFAULT_HOME and not any(x["engine"] == engine for x in accs):
                    home = Path(eng.DEFAULT_HOME)       # its first account is the program's own usual folder: nothing set
                if os.path.exists(home) and any(accounts.expand(x["home"]) == accounts.expand(home) for x in accs):
                    return {"error": "That folder already belongs to another account."}
                try:
                    home.mkdir(parents=True, exist_ok=True)
                    copied = []
                    if body.get("copy"):     # so it behaves like that program's first account: same settings, same instructions
                        first = next((x for x in self.accounts() if x["engine"] == engine), None)
                        for f in eng.COPY:
                            src = Path(first["home"] if first else eng.DEFAULT_HOME) / f
                            if src.is_file() and not (home / f).exists():
                                shutil.copy2(src, home / f)
                                copied.append(f)
                    accs.append({"id": aid, "name": name, "engine": engine, "home": str(home)})
                    accounts.save(ACCOUNTS, data)
                except OSError as e:
                    return {"error": f"Couldn't make its folder: {e.strerror or e}"}
                self._accts = (None, None)
                threading.Thread(target=self.check_signins, args=(aid,), daemon=True).start()
                return {"ok": f"Added “{name}”." + (f" Copied {' and '.join(copied)} from {first['name'] if first else accounts.tilde(eng.DEFAULT_HOME)}." if copied else "") + " Sign in to use it.", "id": aid}
            if not acc:
                return {"error": "That account is no longer listed."}
            if what == "rename":
                name = " ".join(str(body.get("name") or "").split())[:60]
                if not name:
                    return {"error": "Give it a name."}
                if any(x["name"].lower() == name.lower() and x["id"] != acc["id"] for x in accs):
                    return {"error": "There is already an account with that name."}
                acc["name"] = name
            elif what == "remove":
                if acc["id"] == "default":
                    return {"error": "The default account can't be removed."}
                running = [a for a in self.rows() if a.get("account") == acc["id"] and not a.get("signin")]
                if running:
                    return {"error": f"{len(running)} agent{'s' if len(running) != 1 else ''} still run on “{acc['name']}”. Close {'them' if len(running) != 1 else 'it'} first."}
                accs.remove(acc)
                if data["manager"] == acc["id"]:
                    data["manager"] = "default"
            elif what == "manager":
                eng = engines.get(acc["engine"])
                if not eng or "manager" not in eng.FEATURES:
                    return {"error": "The manager can only run on a Claude account."}
                data["manager"] = acc["id"]
            elif what != "signin":
                return {"error": "Unknown action."}
            if what != "signin":
                try:
                    accounts.save(ACCOUNTS, data)
                except OSError as e:
                    return {"error": f"Couldn't save the accounts: {e.strerror or e}"}
                self._accts, self._rows = (None, None), (0.0, [])
                return {"ok": {"rename": f"Renamed to “{acc['name']}”.", "remove": f"Removed “{acc['name']}” from the list. Its folder is kept: {accounts.tilde(accounts.expand(acc['home']))}",
                               "manager": f"The manager now runs on “{acc['name']}”."}[what]}
        # Sign in: an ordinary agent under that account, so its own sign-in screen shows in this app's terminal.
        acc = self.account(acc["id"])
        title = f"Sign in: {acc['name']}"
        if any(a["title"] == title and a["tmux"] for a in self.rows()):
            return {"ok": "Its sign-in terminal is already open.", "title": title}
        eng = self.engine(acc)
        if not eng:
            return {"error": f"This app has no “{acc['engine']}” engine installed."}
        name = self.track(self.v.tmux_start(title, str(self.v.WORKSHOP), eng.start_command(acc, title, str(self.v.WORKSHOP))), title, acc, signing=True)
        problem = self.started(name)
        self._rows = (0.0, [])
        if problem:
            self.signins.pop(name, None)
            return {"error": "It stopped straight away. Its terminal said: " + problem}
        return {"ok": f"Opening {eng.LABEL}'s sign-in for “{acc['name']}”. Finish it in its terminal.", "title": title}

    # -- what the page can do
    def act(self, name, body):
        v = self.v
        self._health = (0.0, None)          # anything he changes may change what "is everything working?" says
        if name in ("new", "starter") and body.get("by") and body.get("by") != "manager":
            return {"error": "Starting agents needs the user's say-so. He can allow it in Settings, under Manager."}
        if name == "new":
            task, folder = str(body.get("task", "")).strip(), os.path.realpath(str(body.get("folder") or v.WORKSHOP))
            if not task or len(task) > 120:
                return {"error": "Give the agent a short label."}
            if not os.path.isdir(folder) or not (folder + "/").startswith(HOME + "/"):
                return {"error": "That folder doesn't exist."}
            acc = self.account(body.get("account"))
            eng = self.engine(acc)
            if not eng:
                return {"error": f"This app has no “{acc['engine']}” engine installed."}
            extra = self.rules_flag(task, folder, acc)
            if NEW_PREFIX and body.get("by"):       # a test copy: what its manager starts is a test agent (named, placed and priced as one)
                task, folder, extra = (NEW_PREFIX + task)[:120], NEW_FOLDER or folder, (extra + " " + NEW_EXTRA).strip()
            # Two agents in one code repo overwrite each other's work, so the second one gets its own
            # isolated copy (a git worktree), where its engine can make one. The workshop root is shared on purpose.
            crowded = [a for a in self.rows() if a["cwd"] and Path(a["cwd"]) == Path(folder)]
            if crowded and Path(folder) != v.WORKSHOP and (Path(folder) / ".git").exists():
                extra = (extra + " " + eng.worktree_option(re.sub(r"[^a-z0-9]+", "-", task.lower()).strip("-")[:40] or "agent")).strip()
            # An agent the manager starts for him never starts empty: its first instruction is the manager's line with
            # his own message under it, word for word, and anything he attached (copied by the app, never retyped).
            how, first = {}, str(body.get("first") or "").strip()
            if body.get("by") == "manager":
                mids = [str(x) for x in dict.fromkeys([body.get("said")] + (body.get("with") if isinstance(body.get("with"), list) else [])) if x]
                missing = [x for x in mids[1:] if not self.said(x)]
                if missing:
                    return {"error": "No message of the user's has the number " + ", ".join(missing) + ". Use the number shown as [The user, message …] in the thread."}
                got = [g for g in (self.said(x) for x in mids) if g]
                if got or first:
                    words = carry(first or "Do what the user asks below, then report back.", got)
                    files = [f for x in mids for f in self.said_files(x)]
                    if files:
                        words += "\n\nHe attached these. Look at them first:\n" + "\n".join(dict.fromkeys(files))
                    try:
                        STARTS.mkdir(parents=True, exist_ok=True)
                        note = STARTS / f"{int(time.time() * 1000)}.txt"
                        note.write_text(words)
                        how["prompt_file"] = note
                    except OSError:
                        return {"error": "Couldn't prepare the instruction for the new agent."}
            problem = self.start(acc, task, folder, extra=extra, code=body.get("code"), **how)
            self._rows = (0.0, [])
            if problem:
                return {"error": "It stopped straight away. Its terminal said: " + problem}
            return {"ok": f"Started “{task}”" + (" with its first instruction and his message in full." if how else ". It has no instruction yet: send it one.")}
        if name == "starter" and body.get("id") != "review":
            fields = {k: str(val).strip()[:8000] for k, val in (body.get("fields") or {}).items()}
            made = starter(str(body.get("id")), fields)
            if isinstance(made, str):
                return {"error": made}
            label, words = made
            folder = os.path.realpath(str(body.get("folder") or v.WORKSHOP))    # the folder picked in the dialog
            if not os.path.isdir(folder) or not (folder + "/").startswith(HOME + "/"):
                return {"error": "That folder doesn't exist."}
            files = self.attached(body.get("files"))
            if files:
                words += "\n\nI attached these for you. Look at them first:\n" + "\n".join(files)
            try:        # the instruction goes through a file so that long, many-line text reaches the agent whole
                STARTS.mkdir(parents=True, exist_ok=True)
                note = STARTS / f"{int(time.time() * 1000)}.txt"
                note.write_text(words)
            except OSError:
                return {"error": "Couldn't prepare the instruction for the new agent."}
            acc = self.account(body.get("account"))
            problem = self.start(acc, label, folder, prompt_file=note, extra=self.rules_flag(label, folder, acc), code=body.get("code"))
            self._rows = (0.0, [])
            if problem:
                return {"error": "It stopped straight away. Its terminal said: " + problem}
            return {"ok": f"Started “{label}”.", "title": label}
        if name in ("open", "reveal"):
            path = str(body.get("path", ""))
            if not self.may_show(path):
                return {"error": "That file can't be opened from here."}
            if compat and not compat.IS_MAC:      # Windows (WSL) or Linux: its own way of opening files
                return {"ok": "Opened."} if compat.open_path(path, reveal=name == "reveal") else {"error": "Couldn't open it on this computer."}
            subprocess.run([MAC_OPEN, "-R", path] if name == "reveal" else [MAC_OPEN, path], timeout=15)
            return {"ok": "Opened."}
        if name == "resume":
            sid = re.sub(r"[^A-Za-z0-9-]", "", str(body.get("sid", "")))
            entry = next((e for e in self.past if e["sid"] == sid), None)
            if not entry:
                self.index_past()
                entry = next((e for e in self.past if e["sid"] == sid), None)
            if not entry:
                return {"error": "That conversation is no longer on this Mac."}
            live = next((a for a in self.rows() if a["sid"] == sid), None)
            if live:
                return {"ok": "It's already open.", "pid": live["pid"]}
            if not os.path.isdir(entry["cwd"]):
                return {"error": "The folder that conversation ran in is gone, so it can't be reopened."}
            acc = self.account(entry.get("account"))
            label = self.past_title(entry)
            problem = self.start(acc, label, entry["cwd"], resume=sid, extra=self.rules_flag(label, entry["cwd"], acc))
            self._rows = (0.0, [])
            if problem:
                return {"error": "It couldn't be reopened. Its terminal said: " + problem}
            return {"ok": "Reopening it. It will appear in a moment.", "sid": sid}
        if name.startswith(("slackin-", "draft-")) and not body.get("by"):      # his Slack cards and drafts tray: from the page only
            return self.inbox_act(name, body)
        by = str(body.get("by") or "")              # "manager" or "watch" when it comes through agentctl; empty from the page
        if name == "suggest":
            a = self.find_agent(body.get("agent"))
            if not a:
                return {"error": "No single agent matches that name. Run `agentctl list` and use its number."}
            text = str(body.get("text", "")).strip()
            if not text:
                return {"error": "Give the message to suggest."}
            return self.file_idea(a, text, str(body.get("why", "")), str(body.get("source", "")), by or "manager")
        if name == "idea":          # the user answering a suggestion: send it, line it up, or dismiss it
            idea = next((i for i in self.ideas if i.get("id") == body.get("id")), None)
            if not idea:
                return {"error": "That suggestion is no longer there."}
            out = {"ok": "Dismissed."}
            if body.get("do") in ("send", "queue"):
                a = next((x for x in self.rows() if x["sid"] == idea["sid"]), None)
                if not a:
                    return {"error": "That agent is no longer running. Dismiss this, or reopen the agent from History first."}
                text = str(body.get("text") or idea["text"]).strip()
                out = self.act("queue" if body["do"] == "queue" or a["group"] == "working" else "send", {"pid": a["pid"], "text": text})
                if "error" in out:
                    return out
            with self.qlock:
                self.ideas = [i for i in self.ideas if i.get("id") != idea["id"]]
                self.keep(IDEAS, self.ideas)
            return out
        if name == "manager":       # the manager session: start it if it isn't running
            m = next((x for x in self.rows() if x["tmux"] and x["title"] == "Manager"), None)
            if m:
                return {"ok": "", "pid": m["pid"]}
            try:
                if not BRIEF.exists():
                    BRIEF.write_text(DEFAULT_BRIEF)
                STARTS.mkdir(parents=True, exist_ok=True)
                note = STARTS / f"{int(time.time() * 1000)}.txt"
                note.write_text(BRIEF.read_text())
            except OSError:
                return {"error": "Couldn't prepare the manager's instructions."}
            problem = self.start(self.manager_account(), "Manager", str(v.WORKSHOP), prompt_file=note, code=False)
            self._rows = (0.0, [])
            return {"error": "The manager stopped straight away. Its terminal said: " + problem} if problem else {"ok": "Starting the manager.", "title": "Manager"}
        if name == "watch-save":    # the watch rules, as edited in Settings
            rules = []
            for r in (body.get("rules") or [])[:20]:
                if isinstance(r, dict):
                    old = next((x for x in self.watch["rules"] if x.get("id") == r.get("id")), {})
                    rules.append({"id": str(r.get("id") or int(time.time() * 1000)), "name": str(r.get("name") or "")[:80], "slack": str(r.get("slack") or "")[:600],
                                  "meetings": str(r.get("meetings") or "")[:600], "agents": str(r.get("agents") or "")[:400], "every": int(r.get("every") or 15),
                                  "on": bool(r.get("on")), "last": old.get("last"), "checked": old.get("checked"), "note": old.get("note", "")})
            with self.qlock:
                self.watch["rules"] = rules
                self.keep(WATCH, self.watch)
            return {"ok": "Saved."}
        if name == "watch-now":
            rule = next((x for x in self.watch["rules"] if x.get("id") == body.get("id")), None)
            if not rule:
                return {"error": "That watch is gone."}
            if self.watching:
                return {"error": "A check is already running."}
            threading.Thread(target=self.watch_run, args=(rule,), daemon=True).start()
            return {"ok": "Checking now. Anything it finds appears as suggestions."}
        if name == "windows-save":  # the named sets of folders that can each have a window
            self.windows = [{"id": re.sub(r"[^\w-]", "", str(w.get("id") or ""))[:40] or str(int(time.time() * 1000)), "name": str(w.get("name") or "")[:60],
                             "folders": str(w.get("folders") or "")[:1000]} for w in (body.get("windows") or [])[:20] if isinstance(w, dict)]
            self.keep(WINDOWS, self.windows)
            return {"ok": "Saved."}
        if name == "thread-say":    # the user talking to the manager
            text, files = str(body.get("text", "")).strip(), self.attached(body.get("files"))
            if not text and not files:
                return {"error": "Say something first."}
            if self.thinking:
                return {"error": "The manager is still working on the last thing you said."}
            found = HOOK.search(text)
            if found:
                self.thread.append({"id": int(time.time() * 1000), "at": time.time(), "from": "you", "kind": "say", "text": HOOK.sub("(the Slack webhook address)", text)[:4000]})
                problem = self.hook_post(found.group(0), "Agents manager: phone alerts are set up. When an agent needs you, the message will arrive here.")
                if problem:
                    self.tell("reply", f"I tried that Slack address and it did not work ({problem}), so I have not saved it. Nothing has changed: I still message you directly.")
                else:
                    self.policy["slack_hook"], self.policy["slack"] = found.group(0), True
                    self.keep(POLICY, self.policy)
                    try:
                        os.chmod(POLICY, 0o600)
                    except OSError:
                        pass
                    self.tell("reply", "Saved, and I just posted a test message to that Slack channel. From now on, when you are needed I post there instead of messaging you directly. If your phone did not buzz, check that channel's notification setting is set to all new messages.")
                return {"ok": ""}
            mid = int(time.time() * 1000)
            self.thread.append({"id": mid, "at": time.time(), "from": "you", "kind": "say", "text": text[:20000], "files": [re.sub(r"^\d+-", "", os.path.basename(f)) for f in files]})
            self.keep(THREAD, self.thread)
            self.keep_said(mid, text, files)
            threading.Thread(target=self.hear, args=(text, files, mid), daemon=True).start()
            return {"ok": ""}
        if name == "thread-answer": # the user answering one of the manager's questions with the ready answers (or his own words)
            m = next((x for x in self.thread if x.get("id") == body.get("id")), None)
            a = m and next((x for x in self.rows() if x["sid"] == m.get("sid")), None)
            if not m or not a:
                return {"error": "That agent is no longer running."}
            text = str(body.get("text", "")).strip()
            picks = body.get("picks")
            if not text and isinstance(picks, list) and picks:          # answers by number, one per question, as he gives them from his phone
                needs = (m.get("card") or {}).get("needs") or []
                if m.get("card", {}).get("picker"):
                    return {"error": "That one is a live multiple-choice question: answer it with `agentctl pick`."}
                if len(picks) > len(needs) or not all(isinstance(k, int) and 1 <= k <= len(needs[i]["options"]) for i, k in enumerate(picks)):
                    return {"error": "Those numbers don't match its questions. It has " + "; ".join(f"Q{i + 1} with {len(n['options'])} answers" for i, n in enumerate(needs)) + "."}
                text = "\n".join(needs[i]["options"][k - 1]["say"] for i, k in enumerate(picks))
            files = self.attached(body.get("files"))
            if m.get("state") != "open":
                return {"error": "That question is already settled."}
            if not text and not files:
                return {"error": "Pick an answer or write one."}
            if not (a["tmux"] or a["term"]):
                if not body.get("here"):
                    return {"error": f"It runs in {a['where']}, which this app can't type into. In the Agents app, use “Continue it here and send” on its question (from the command line: add --here)."}
                a, why = self.continue_here(a)
                if not a:
                    return {"error": why}
            r = self.act("queue" if a["group"] == "working" else "send", {"pid": a["pid"], "text": text, "files": files})
            if "error" in r:
                return r
            needs = [] if (m.get("card") or {}).get("picker") else (m.get("card") or {}).get("needs") or []
            guess = m.get("guess") if isinstance(m.get("guess"), dict) and m["guess"].get("text") else None
            gk, change = scoring.compare(guess["text"], text) if guess else ("", 0.0)
            if gk:
                m["guess_kind"] = gk
                self.guesses.append({"at": time.time(), "stop_kind": m.get("stop_kind") or "other", "guess_kind": gk, "change": change})
                self.guess_offer(m.get("stop_kind") or "other")
            if not needs and guess:              # a report he answered: filed only for the guess score
                try:
                    BRAIN.mkdir(parents=True, exist_ok=True)
                    with open(OUTCOMES, "a") as f:
                        f.write(json.dumps({"at": time.time(), "agent": a["title"], "cwd": a["cwd"], "stop": "report", "stop_kind": m.get("stop_kind") or "other", "did": m.get("text", "")[:600],
                                            "sent": text, "guess": guess["text"], "guess_kind": gk, "change": change, "guess_based": guess.get("based")}) + "\n")
                except OSError:
                    pass
            if needs:
                drafted = "\n".join(n["options"][n["pick"]]["say"] for n in needs if n.get("pick", -1) >= 0)
                ready = {o["say"].strip() for n in needs for o in n["options"]}
                lines = [l.strip() for l in text.split("\n") if l.strip()]
                kind = ("as drafted" if drafted.strip() and all(n.get("pick", -1) >= 0 for n in needs) and text.strip() == drafted.strip()
                        else "another ready answer" if lines and all(l in ready for l in lines) else "his own words")
                self.score["n"] += 1
                self.score["as_drafted"] += kind == "as drafted"
                sk = m.get("stop_kind") or "other"
                rec = self.kinds.setdefault(sk, {"n": 0, "as_drafted": 0})
                rec["n"] += 1
                rec["as_drafted"] += kind == "as drafted"
                if (sk not in NEVER_AUTO and rec["n"] >= EARN_N and rec["as_drafted"] / rec["n"] >= EARN_RATE
                        and sk not in self.policy.get("auto_kinds", []) and sk not in self.policy.get("offered", [])):
                    self.policy["offered"] = self.policy.get("offered", []) + [sk]
                    self.keep(POLICY, self.policy)
                    self.tell("offer", f"You have sent my draft unchanged {rec['as_drafted']} of the last {rec['n']} times an agent stopped on “{sk}”. Want me to answer those by myself from now on? "
                                       "Anything that leaves this Mac, deletes, or needs your eye still comes to you, and you can take it back any time under Rules & record.", offer_kind=sk, state="open")
                try:
                    BRAIN.mkdir(parents=True, exist_ok=True)
                    with open(OUTCOMES, "a") as f:
                        f.write(json.dumps({"at": time.time(), "agent": a["title"], "cwd": a["cwd"], "kind": kind, "stop_kind": sk, "did": m.get("text", "")[:600],
                                            "questions": [n["q"] for n in needs], "drafted": drafted, "sent": text,
                                            "based": [n["based"] for n in needs if n.get("based")],
                                            **({"guess": guess["text"], "guess_kind": gk, "change": change, "guess_based": guess.get("based")} if guess else {})}) + "\n")
                except OSError:
                    pass
            m["state"], m["answer"], m["files"] = "answered", text, [re.sub(r"^\d+-", "", os.path.basename(f)) for f in files]
            self.keep(THREAD, self.thread)
            self.mark_seen(a["sid"])
            return {"ok": f"Told {a['title']}."}
        if name == "notify":        # who may ping him: per agent name, so every copy of one conversation follows it
            title, mode = str(body.get("title") or ""), str(body.get("mode") or "all")
            if not title or mode not in ("all", "decisions", "mute"):
                return {"error": "Pick everything, decisions only, or muted."}
            notify = dict(self.policy.get("notify", {}))
            notify.pop(title, None)
            if mode != "all":
                notify[title] = mode
            self.policy["notify"] = notify
            self.keep(POLICY, self.policy)
            if mode == "mute":
                for m in self.thread:
                    if m.get("agent") == title and m.get("kind") in ("ask", "report") and m.get("state") == "open":
                        m["state"] = "passed"
                self.keep(THREAD, self.thread)
            self._rows = (0.0, [])
            return {"ok": {"all": f"“{title}” can notify you about everything again.", "decisions": f"“{title}” will only reach you when it needs a decision.", "mute": f"“{title}” is muted."}[mode]}
        if name == "auto-kind":     # let the manager answer one kind of stop by itself, or take that back
            kind = str(body.get("kind") or "")
            if kind not in STOP_KINDS or (body.get("on") and kind in NEVER_AUTO):
                return {"error": "That kind of stop always comes to you."}
            self.policy["auto_kinds"] = [k for k in self.policy.get("auto_kinds", []) if k != kind] + ([kind] if body.get("on") else [])
            self.keep(POLICY, self.policy)
            for m in self.thread:
                if m.get("kind") == "offer" and m.get("offer_kind") == kind and m.get("state") == "open":
                    m["state"], m["answer"] = "answered", "Yes, answer those for me." if body.get("on") else "No, keep asking me."
            self.keep(THREAD, self.thread)
            return {"ok": f"I will answer “{kind}” stops by myself." if body.get("on") else f"“{kind}” stops come to you."}
        if name == "thread-dismiss":    # he has seen a report and has nothing to say to the agent, or he clears a question he will not answer here
            m = next((x for x in self.thread if x.get("id") == body.get("id")), None)
            if m and m.get("state") == "open":
                m["state"] = "dismissed" if m.get("kind") == "ask" else "passed"
                self.keep(THREAD, self.thread)
                self.mark_seen(m.get("sid"))
            return {"ok": ""}
        if name == "seen":              # he opened an agent, or read what it wrote: what it finished is no longer new to him
            sid = str(body.get("sid") or "")
            if sid and any(x["sid"] == sid for x in self.rows()):
                self.mark_seen(sid)
            return {"ok": ""}
        if name == "code-mode":     # start new agents in Code Mode (Claude Code, experimental)
            self.policy["code"] = bool(body.get("on"))
            self.keep(POLICY, self.policy)
            return {"ok": "New agents will start in Code Mode. Ones already running stay as they are." if body.get("on") else "New agents will start without Code Mode. Ones already running stay as they are."}
        if name == "rules":         # give every agent this app starts his working rules
            self.policy["rules"] = bool(body.get("on"))
            self.keep(POLICY, self.policy)
            return {"ok": "New agents will get your working rules." if body.get("on") else "New agents will start without your working rules."}
        if name == "open-source":   # a file a record answer cites: a project card, the who-is-who list, or a file in the workshop folder
            try:
                target = Path(str(body.get("path") or "")).expanduser().resolve()
            except (OSError, ValueError):
                return {"error": "That file isn't there."}
            inside = any(str(target).startswith(str(Path(base).resolve()) + os.sep) for base in (PROJECTS, BRAIN / "people.md", self.v.WORKSHOP)) or target == (BRAIN / "people.md").resolve()
            if not inside or not target.is_file() or SECRET.search(str(target)):
                return {"error": "That file isn't there."}
            if compat and not compat.IS_MAC:
                return {"ok": "Opened."} if compat.open_path(target, text=True) else {"error": "Couldn't open it on this computer."}
            subprocess.run([MAC_OPEN, "-t", str(target)] if target.suffix in (".md", ".txt", ".json") else [MAC_OPEN, str(target)], timeout=15)
            return {"ok": "Opened."}
        if name in ("open-rules", "open-playbook", "open-shot"):
            target = RULES if name == "open-rules" else PLAYBOOK if name == "open-playbook" else SHOTS / os.path.basename(str(body.get("name") or ""))
            if not target.is_file():
                return {"error": "That file isn't there."}
            if compat and not compat.IS_MAC:      # Windows (WSL) or Linux
                return {"ok": "Opened."} if compat.open_path(target, text=name != "open-shot") else {"error": "Couldn't open it on this computer."}
            subprocess.run([MAC_OPEN, str(target)] if name == "open-shot" else [MAC_OPEN, "-t", str(target)], timeout=15)
            return {"ok": "Opened."}
        if name == "auto-answers":  # may the manager answer routine things by itself (off: it drafts the answer and he sends it)
            self.policy["auto"] = bool(body.get("on"))
            self.keep(POLICY, self.policy)
            return {"ok": "The manager will answer routine things by itself again." if body.get("on") else "The manager will draft routine answers for you to send."}
        if name == "spend-settings":    # his daily limit, the pace warning, and the most one agent may spend in an hour before he hears
            cfg = dict(self.policy.get("spend") or {})
            for k in ("limit", "hot"):
                if k in body:
                    try:
                        v = float(body[k]) if body[k] not in (None, "", False) else None
                    except (TypeError, ValueError):
                        return {"error": "That isn't a dollar amount."}
                    if v is not None and not 0 < v < 1_000_000:
                        return {"error": "Give an amount above $0."}
                    cfg[k] = v
            if "warn" in body:
                cfg["warn"] = bool(body["warn"])
            self.policy["spend"] = cfg
            self.keep(POLICY, self.policy)
            return {"ok": ""}
        if name == "phone-reach":   # put unanswered questions on his phone
            self.policy["phone"] = bool(body.get("on"))
            self.keep(POLICY, self.policy)
            return {"ok": ""}
        if name == "slack-reach":   # also message him on Slack when he is needed
            self.policy["slack"] = bool(body.get("on"))
            self.keep(POLICY, self.policy)
            return {"ok": ""}
        if name == "orders-save":   # the user's standing orders
            try:
                ORDERS.write_text(str(body.get("text") or "")[:20000])
            except OSError:
                return {"error": "Couldn't save them."}
            self.cards = {}             # read every waiting agent again under the new orders
            return {"ok": "Saved. The cards are being read again with them."}
        if name == "policy":        # may the manager start agents by itself
            self.policy["start"] = bool(body.get("start"))
            self.keep(POLICY, self.policy)
            return {"ok": ""}
        if name.startswith("account-"):
            return self.account_act(name[8:], body)
        a = next((x for x in self.rows() if x["pid"] == body.get("pid")), None)
        if not a:
            return {"error": "That agent is no longer running."}
        if name == "hands-off":     # leave this agent to the user: the manager still reports on it, but never answers it
            off = [s for s in self.policy.get("off", []) if s != a["sid"]] + ([a["sid"]] if body.get("on") else [])
            self.policy["off"] = off[-200:]
            self.keep(POLICY, self.policy)
            return {"ok": "The manager will leave this agent to you." if body.get("on") else "The manager will handle routine things on this agent again."}
        if name in ("rename", "fresh"):     # his own, from the page: never through agentctl
            if by:
                return {"error": "Only the user can do that, from the app."}
            return self.rename(a, body.get("name")) if name == "rename" else self.fresh_start(a)
        if by == "manager" and MANAGE_ONLY and not a["title"].startswith(MANAGE_ONLY):
            return {"error": "This is a test copy: only the test agent can be acted on."}
        if by == "manager" and name in ("send", "queue", "interrupt") and str(body.get("text", "")).strip():
            mids = [body.get("said")] + [x for x in (body.get("with") if isinstance(body.get("with"), list) else [])]
            missing = [str(x) for x in mids[1:] if not self.said(x)]
            if missing:
                return {"error": "No message of the user's has the number " + ", ".join(missing) + ". Use the number shown as [The user, message …] in the thread."}
            mids = list(dict.fromkeys(str(x) for x in mids if x))
            got = [self.said(x) for x in mids]
            files = list(dict.fromkeys(self.attached(body.get("files")) + [f for x in mids for f in self.said_files(x)]))
            body = dict(body, text=carry(str(body["text"]), [g for g in got if g]), files=files)
        if by:                      # the manager or the watch, through agentctl: suggest unless this agent is theirs to drive
            free = by == "manager"          # his answer on 2026-11-30: everything routine, on all agents
            if name in ("send", "queue", "interrupt") and not free:
                text = str(body.get("text", "")).strip()
                return self.file_idea(a, text, "Asked for through the manager", "", by) if text else {"error": "Give the message."}
            if name not in ("send", "queue", "interrupt", "pick", "flush", "end") or not free:
                return {"error": "This agent is suggest-only. Use `agentctl suggest`, or ask the user to let you act on it in the app."}
        if name == "starter":       # ready for review: an instruction for an agent that already has the change
            if not (a["tmux"] or a["term"]):
                return {"error": f"This agent runs in {a['where']}. Move it here first."}
            if a["group"] == "working" or self.queues.get(a["sid"]):
                name, body = "queue", {"text": REVIEW}
            else:
                return {"ok": "Asked it to get the change ready for review."} if self.type_into(a, REVIEW) else {"error": "Couldn't type into its terminal."}
        if name == "queue":
            text, files = str(body.get("text", "")).strip(), self.attached(body.get("files"))
            if not (text or files) or len(text) > 20000:
                return {"error": "Nothing to line up."}
            if not (a["tmux"] or a["term"]):
                return {"error": f"This agent runs in {a['where']}. Move it here to line up instructions for it."}
            with self.qlock:
                self.queues.setdefault(a["sid"], []).append({"id": self.qnext, "text": text, "files": files})
                self.remember("lined up", a, [{"text": text, "files": files}])
                self.qnext += 1
                n = len(self.queues[a["sid"]])
                self.save_queues()
            return {"ok": "Lined up. It goes out when this agent finishes." if a["group"] == "working" or n > 1 else "Sending it now."}
        if name == "unqueue":
            with self.qlock:
                self.remember("removed by hand", a, [i for i in self.queues.get(a["sid"], []) if i.get("id") == body.get("id")])
                left = [i for i in self.queues.get(a["sid"], []) if i.get("id") != body.get("id")]
                if left:
                    self.queues[a["sid"]] = left
                else:
                    self.queues.pop(a["sid"], None)
                self.save_queues()
            return {"ok": "Removed."}
        if name == "pick":          # press one of the numbered choices Claude Code is showing in its terminal
            if not a["tmux"]:
                return {"error": f"This agent runs in {a['where']}. Answer it there."}
            self._spin.pop(("s", a["pid"]), None)
            now = self.picker(a)
            if not now or now["key"] != body.get("key"):
                return {"error": "That choice is no longer on its screen. Look again."}
            target = f"={a['tmux']}:"
            if body.get("next"):                        # done with a pick-several question: move on
                v.tmux("send-keys", "-t", target, "Tab")
            else:
                n = body.get("n")
                if not isinstance(n, int) or not any(o["n"] == n for o in now["options"]):
                    return {"error": "That isn't one of its choices."}
                v.tmux("send-keys", "-t", target, str(n))
                picked = next(o["label"] for o in now["options"] if o["n"] == n)
                self.remember("picked", a, [{"text": now["title"] + " -> " + picked, "files": []}])
                for m in self.thread:
                    if m.get("sid") == a["sid"] and m.get("kind") == "ask" and m.get("state") == "open" and m.get("card", {}).get("picker"):
                        m["answer"] = ((m.get("answer") or "") + "; " + picked).strip("; ")[:600]
            time.sleep(0.6)
            self._spin.pop(("s", a["pid"]), None)
            self._rows = (0.0, [])
            return {"ok": ""}
        if name == "aside":         # a side question: answered without stopping or changing its work
            if not a["tmux"]:
                return {"error": f"Side questions need the agent in this app. This one runs in {a['where']}."}
            if not self.can(a, "aside"):
                return {"error": "This agent's program has no side questions."}
            question = str(body.get("text", "")).strip()
            if not question:
                return {"error": "Type the question first."}
            return self.aside(a, question[:2000])
        if name == "aside-clear":   # put a side answer (or all of them) away
            with self.qlock:
                keep = [] if not body.get("id") else [x for x in self.asides.get(a["sid"], []) if x.get("id") != body.get("id")]
                if keep:
                    self.asides[a["sid"]] = keep
                else:
                    self.asides.pop(a["sid"], None)
                try:
                    ASIDES.write_text(json.dumps(self.asides))
                except OSError:
                    pass
            return {"ok": ""}
        if name == "qmode":         # lined-up messages go out one at a time, or all together as one message
            mode = "all" if body.get("mode") == "all" else "one"
            self.qmode[a["sid"]] = self.qdefault = mode
            self.save_modes()
            return {"ok": ""}
        if name == "flush":         # send what is lined up now instead of waiting for it to finish
            if not (a["tmux"] or a["term"]):
                return {"error": f"This agent runs in {a['where']}. Move it here to send to it from this app."}
            went = self.deliver(a, again=True)
            if went is None:
                return {"error": "Nothing is lined up."}
            if went == "held":
                return {"error": "It was typed in but didn't show up in its conversation. It is still lined up; look at its terminal."}
            if not went:
                return {"error": "Couldn't type into that terminal just now."}
            return {"ok": "Sent. It reads it at its next step." if a["group"] == "working" else "Sent."}
        if name == "interrupt":     # stop what it is doing, then send: the message given, or else what is lined up
            if not a["tmux"]:
                return {"error": f"This agent runs in {a['where']}. Press Esc in its own window to interrupt it."}
            text, files = str(body.get("text", "")).strip(), self.attached(body.get("files"))
            if not (text or files) and not self.queues.get(a["sid"]):
                return {"error": "Nothing to send."}
            if a["group"] == "working":
                v.tmux("send-keys", "-t", f"={a['tmux']}:", "Escape")
                for _ in range(20):                 # give it a moment to stop before typing
                    time.sleep(0.4)
                    self._rows = (0.0, [])
                    cur = next((x for x in self.rows() if x["pid"] == a["pid"]), None)
                    if not cur:
                        return {"error": "That agent is no longer running."}
                    a = cur
                    if a["group"] != "working":
                        break
                time.sleep(0.5)
            if text or files:
                size = self.size_now(a, text)
                went = self.type_into(a, text, files)
                self.qsent[a["sid"]] = {"at": time.time(), "busy": False}      # what is lined up waits for this one to finish
                self.remember("interrupted and sent" if went else "could not be typed in", a, [{"text": text, "files": files}])
                if went and not self.arrived(a["sid"], size):
                    return {"error": "It was interrupted and the message typed in, but it didn't show up in its conversation. It is still in the box; send it again."}
            else:
                went = self.deliver(a, again=True)
                if went == "held":
                    return {"error": "It was interrupted, but the message didn't show up in its conversation. It is still lined up; look at its terminal."}
            self._rows = (0.0, [])
            return {"ok": "Interrupted, then sent."} if went else {"error": "It was interrupted, but its terminal couldn't be typed into. Send it again."}
        if name == "move":
            # Close the agent where it runs now and reopen the same conversation in a terminal this page owns.
            if a["tmux"]:
                return {"error": "This agent already lives here."}
            if a["where"] == "VS Code" or not a["sid"]:
                return {"error": "This agent can't be moved from here."}
            if a["group"] != "waiting":
                return {"error": "Wait until this agent has finished what it is doing, then move it."}
            os.kill(a["pid"], signal.SIGTERM)
            for _ in range(40):
                if not v.alive(a["pid"]):
                    break
                time.sleep(0.25)
            else:
                return {"error": "It didn't close when asked, so nothing was moved. Type /exit in its terminal and try again."}
            acc = self.account(a.get("account"))
            problem = self.start(acc, a["title"], a["cwd"] or HOME, resume=a["sid"], extra=self.rules_flag(a["title"], a["cwd"], acc))
            self._rows = (0.0, [])
            if problem:
                return {"error": "It closed where it was, but didn't reopen here. Reopen it from History. Its terminal said: " + problem}
            return {"ok": "Moved. It will reappear here in a moment.", "sid": a["sid"]}
        if name == "continue-here":
            row, why = self.continue_here(a)
            return {"ok": "It is open in this app now. The VS Code tab is as it was; close it there." if a["where"] == "VS Code" else "Moved.", "sid": row["sid"]} if row else {"error": why}
        if name == "jump":
            if a["tmux"]:
                return {"ok": ""}
            if a["where"] == "VS Code" and compat and not compat.IS_MAC:
                return {"error": "This agent runs in VS Code; switch to it there."}
            if a["where"] == "VS Code":
                subprocess.run([MAC_OPEN, "-b", "com.microsoft.VSCode"], capture_output=True, timeout=15)
                return {"ok": ""}
            if a["term"]:
                v.osa(v.GHOSTTY_FOCUS, a["term"])
            elif not (a["dev"] and v.osa(v.TERMINAL_FOCUS, a["dev"])):
                return {"error": f"This agent runs in {a['where']}; switch to it there."}
            return {"ok": ""}
        if name == "stop":
            if not a["tmux"]:
                return {"error": f"This agent runs in {a['where']}. Press Esc in its own window to interrupt it."}
            if a["group"] != "working":
                return {"error": "It isn't doing anything right now."}
            v.tmux("send-keys", "-t", f"={a['tmux']}:", "Escape")
            return {"ok": "Interrupted. It will stop at its next step."}
        if name == "end":
            if a["where"] == "VS Code":
                return {"error": "This agent runs inside VS Code; close it there."}
            try:
                os.kill(a["pid"], signal.SIGTERM)
            except ProcessLookupError:      # it ended by itself a moment ago
                pass
            for _ in range(24):
                if not v.alive(a["pid"]):
                    break
                time.sleep(0.25)
            if a["tmux"]:       # a terminal whose agent was told to quit stays open on its last screen; close it too
                self.sweep()
            self._rows = (0.0, [])
            if v.alive(a["pid"]):
                return {"error": "It hasn't closed yet. It may be finishing a step; try again in a moment."}
            with self.qlock:    # anything still lined up for it would otherwise go out by itself when it is reopened
                if self.queues.pop(a["sid"], None) is not None:
                    self.save_queues()
            return {"ok": "Closed. You can reopen it any time from History."}
        if name == "send":
            text, files = str(body.get("text", "")).strip(), self.attached(body.get("files"))
            if not (text or files):
                return {"error": "Nothing to send."}
            if not (a["tmux"] or a["term"]):
                return {"error": f"This agent runs in {a['where']}, which this app can't type into. Open it and use “Continue it here”, then send."}
            size = self.size_now(a, text)
            if not self.type_into(a, text, files):
                return {"error": "Couldn't type into that terminal just now."}
            if text.startswith("/") and a["tmux"]:      # many commands open a picker in the terminal: say so, so the page can show it
                time.sleep(1.2)
                if self.prompt_box(a["tmux"], a.get("engine") or "claude") is None and not self.side_panel(a["tmux"]):
                    self.remember("sent directly", a, [{"text": text, "files": files}])
                    return {"ok": "That opened in its terminal.", "terminal": True}
            self.remember("sent directly", a, [{"text": text, "files": files}])
            if not self.arrived(a["sid"], size):
                return {"error": "It was typed into the agent but didn't show up in its conversation. Your message is still in the box; look at its terminal, then send it again."}
            if self.queues.get(a["sid"]):       # anything lined up waits for this one to finish first
                self.qsent[a["sid"]] = {"at": time.time(), "busy": False}
            return {"ok": "Sent. It reads it at its next step." if a["group"] == "working" else "Sent."}
        return {"error": "Unknown action."}


def handler(hub, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text/", "application/j")) else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, val in (extra or {}).items():
                self.send_header(k, val)
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            """Only this machine's own page: right Host (blocks DNS rebinding) and the page's token."""
            return self.headers.get("Host") in hosts and secrets.compare_digest(
                self.headers.get("X-Vibe-Token") or "", hub.token)

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            path, query = parts.path, urllib.parse.parse_qs(parts.query)
            if self.headers.get("Host") not in hosts:
                return self.send(403, {"error": "forbidden"})
            if path == "/":
                page = (UI / "index.html").read_text().replace("__TOKEN__", hub.token).replace("__FTOKEN__", hub.ftoken)
                return self.send(200, page, "text/html", {"Content-Security-Policy": (
                    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                    f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}; frame-src 'self'; "
                    "base-uri 'none'; form-action 'none'")})
            if path in ("/app.js", "/app.css"):
                return self.send(200, (UI / path[1:]).read_bytes(),
                                 "text/javascript" if path.endswith(".js") else "text/css")
            if path.startswith("/vendor/") and path[8:] in VENDOR:
                return self.send(200, (UI / "vendor" / path[8:]).read_bytes(), VENDOR[path[8:]])
            if path == "/api/term":
                return self.terminal()
            if path == "/api/ping":
                return self.send(200, {"vibe": True, "watching": bool(hub.pages), "pages": len(hub.pages)})
            if path.startswith("/file/"):
                return self.file(path)
            if not self.allowed():
                return self.send(403, {"error": "forbidden"})
            if path == "/api/hold":
                try:
                    opened = float(query.get("at", ["0"])[0])
                except ValueError:
                    opened = 0.0
                return self.hold(query.get("id", [""])[0][:40], opened, re.sub(r"[^\w-]", "", query.get("ws", [""])[0])[:40])
            if path == "/api/shot":
                name = os.path.basename(query.get("name", [""])[0])
                f = SHOTS / name
                if not self.allowed() or not re.fullmatch(r"[\w.-]+\.(png|jpg)", name) or not f.is_file():
                    return self.send(404, {"error": "no such picture"})
                return self.send(200, f.read_bytes(), "image/png" if name.endswith(".png") else "image/jpeg")
            if path == "/api/checks":         # one morning's checks as data, for its card in the thread
                name = os.path.basename(query.get("name", [""])[0])
                f = DAILY / "cards" / name
                if not re.fullmatch(r"\d{4}-\d\d-\d\d\.json", name) or not f.is_file():
                    return self.send(404, {"error": "Those checks are not on this Mac any more."})
                return self.send(200, f.read_bytes())
            if path == "/api/state":
                return self.send(200, hub.state(query.get("typing", [""])[0], bool(query.get("here"))))
            if path == "/api/full":         # the agent's own reply a thread line is about, word for word
                return self.send(200, hub.full_reply(query.get("id", [""])[0]))
            if path == "/api/project":      # one project card, section by section, exactly as written
                slug = query.get("slug", [""])[0]
                secs = hub.card_sections(slug)
                if secs is None:
                    return self.send(404, {"error": "That project card isn't there."})
                return self.send(200, {"slug": slug, "meta": hub.card_meta(slug), "sections": [{"head": h, "text": t} for h, t in secs]})
            if path == "/api/brief":
                try:
                    since = float(query.get("since", ["0"])[0])
                except ValueError:
                    since = 0
                return self.send(200, hub.brief(since))
            if path == "/api/screens":
                return self.send(200, hub.screens())
            if path == "/api/health":
                return self.send(200, hub.health())
            if path == "/api/history":
                return self.send(200, hub.history(query.get("q", [""])[0][:200]))
            if path == "/api/folders":
                return self.send(200, hub.folders())
            if path == "/api/commands":
                return self.send(200, hub.commands())
            m = re.fullmatch(r"/api/agent/(\d+)/pic", path)
            if m:
                got = hub.sent_picture(int(m.group(1)), query.get("u", [""])[0], query.get("i", ["0"])[0])
                return self.send(200, got[0], got[1]) if got else self.send(404, {"error": "That picture is not in the conversation any more."})
            m = re.fullmatch(r"/api/agent/(\d+)", path)
            if m:
                try:
                    far = int(query.get("turns", ["30"])[0])
                except ValueError:
                    far = 30
                data = hub.agent(int(m.group(1)), detail=query.get("detail", [""])[0] == "1", far=far)
                return self.send(200, data) if data else self.send(404, {"error": "That agent is no longer running."})
            self.send(404, {"error": "not found"})

        def hold(self, page, opened=0.0, ws=""):
            """A connection each open page keeps for as long as it lives. It is how the server knows a
            page is open (a hidden browser window barely polls), and it tells older pages when a newer
            one has opened so they can close themselves: there is only ever one agents window.

            Connections break and are remade (the Mac sleeping, a reload), and a request from a page that
            has already been replaced can arrive late. So a page takes over only if it opened later than
            the current one, or the current one is no longer connected; and a connection that ends
            removes the page only if it is still that page's connection."""
            me = object()
            with hub.plock:
                top, top_at = hub.newest_ws.get(ws, ("", 0.0))          # one page per window; windows don't displace each other
                if opened >= top_at or top not in hub.pages or top == page:
                    hub.newest_ws[ws] = (page, opened)
                hub.pages[page] = me
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Cache-Control", "no-store")
                self.close_connection = True
                self.end_headers()
                while True:
                    top = hub.newest_ws.get(ws, ("", 0.0))[0]
                    self.wfile.write((top + "\n").encode())
                    self.wfile.flush()
                    if top != page:
                        break
                    time.sleep(2)
            except OSError:
                pass
            finally:
                with hub.plock:
                    if hub.pages.get(page) is me:       # a newer connection from the same page stays counted
                        hub.pages.pop(page, None)

        def terminal(self):
            """A live terminal for one agent, over a WebSocket: the browser's keystrokes go to a tmux client
            attached to that agent's session, and what the client draws goes back. A browser can't put the
            token in a header here, so it comes in the address and the Origin must be this page."""
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            one = lambda k, d="": q.get(k, [d])[0]
            if not (self.headers.get("Origin") in {"http://" + h for h in hosts}
                    and secrets.compare_digest(one("t"), hub.token)
                    and self.headers.get("Upgrade", "").lower() == "websocket" and self.headers.get("Sec-WebSocket-Key")):
                return self.send(403, {"error": "forbidden"})
            v, name = hub.v, one("s")
            if name not in v.tmux("list-sessions", "-F", "#{session_name}").splitlines():
                return self.send(404, {"error": "That agent's terminal has closed."})
            size = lambda k, d, lo, hi: max(lo, min(hi, int(one(k)) if one(k).isdigit() else d))
            cols, rows = size("cols", 120, 20, 500), size("rows", 40, 5, 300)
            accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + WS_GUID).encode()).digest()).decode()
            self.send_response(101)
            for k, val in (("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept", accept)):
                self.send_header(k, val)
            self.end_headers()
            self.close_connection = True
            conn = self.connection

            # What scrolled off the top before we attached, pushed above the visible screen so it can be scrolled back to.
            past = v.tmux("capture-pane", "-p", "-e", "-J", "-S", "-4000", "-E", "-1", "-t", f"={name}:")
            if past:
                conn.sendall(ws_frame((past.replace("\n", "\r\n") + "\r\n" * (rows + 1)).encode()))

            master, slave = pty.openpty()
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            client = subprocess.Popen(v.TMUX + ["attach-session", "-t", f"={name}"], stdin=slave, stdout=slave, stderr=slave,
                                      env=v.clean_env(), start_new_session=True)
            os.close(slave)
            os.set_blocking(master, False)
            buf, typed = b"", b""
            try:
                while True:
                    ready, writable, _ = select.select([master, conn], [master] if typed else [], [], 25)
                    if master in ready:
                        try:
                            out = os.read(master, 65536)
                        except BlockingIOError:
                            out = None
                        except OSError:
                            out = b""
                        if out == b"":
                            break                      # the agent's terminal closed
                        if out:
                            conn.sendall(ws_frame(out))
                    if conn in ready:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break                      # the page went away
                        frames, buf = ws_read(buf + chunk)
                        for op, payload in frames:
                            if op == 8:
                                return
                            if op == 9:
                                conn.sendall(ws_frame(payload, 10))
                            elif op in (0, 2):
                                typed += payload
                            elif op == 1:
                                try:
                                    c, r = json.loads(payload)["resize"]
                                    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", int(r), int(c), 0, 0))
                                    client.send_signal(signal.SIGWINCH)
                                except (ValueError, KeyError, TypeError, OSError):
                                    pass
                    if typed and (master in writable or not ready):
                        try:
                            typed = typed[os.write(master, typed[:4096]):]
                        except BlockingIOError:
                            pass
                    if not ready and not writable:
                        conn.sendall(ws_frame(b"", 9))  # keep the connection alive while nothing happens
            except OSError:
                pass
            finally:
                client.terminate()                     # detaches this view; the agent keeps running
                try:
                    client.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    client.kill()
                os.close(master)
                try:
                    conn.sendall(ws_frame(b"", 8))
                except OSError:
                    pass

        def file(self, path):
            _, _, token, rest = path.split("/", 3) if path.count("/") >= 3 else ("", "", "", "")
            target = "/" + urllib.parse.unquote(rest)
            if not secrets.compare_digest(token, hub.ftoken) or not hub.may_show(target):
                return self.send(404, "Not available.", "text/plain")
            ctype = mimetypes.guess_type(target)[0] or "text/plain"
            if kind_of(target) in ("markdown", "table", "text"):
                ctype = "text/plain"
            extra = {}
            if ctype in ("text/html", "image/svg+xml", "application/xhtml+xml", "text/xml", "application/xml"):
                # An agent-built page gets its own throwaway origin: it can run, but can't reach this server's API.
                extra["Content-Security-Policy"] = "sandbox allow-scripts allow-popups"
            with open(target, "rb") as f:
                self.send(200, f.read(20_000_000), ctype, extra)

        def attach(self):
            """Keep a picture or file the page was given (pasted, dropped or picked) so an agent can be handed it."""
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= 40_000_000:
                self.close_connection = True
                return self.send(400, {"error": "That file is empty or larger than 40 MB."})
            data = self.rfile.read(size)
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            given = os.path.basename(q.get("name", ["file"])[0])
            name = re.sub(r"[^A-Za-z0-9._-]+", "-", given).strip("-.")[-80:] or "file"
            if SECRET.search(given) or SECRET.search("/" + given):
                return self.send(400, {"error": "By its name that file may hold passwords or keys, so it wasn't attached."})
            try:
                ATTACH.mkdir(parents=True, exist_ok=True)
                path = ATTACH / f"{int(time.time() * 1000)}-{name}"
                path.write_bytes(data)
            except OSError:
                return self.send(500, {"error": "Couldn't save that file."})
            self.send(200, {"path": str(path), "name": name, "picture": name.lower().endswith(PICTURES)})

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if not self.allowed() or not path.startswith("/api/"):
                return self.send(403, {"error": "forbidden"})
            if path == "/api/attach":
                return self.attach()
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad request"})
            result = hub.act(path[len("/api/"):], body if isinstance(body, dict) else {})
            self.send(400 if "error" in result else 200, result)

    return Handler


def serve(v, port):
    engines.bind(v)
    hub = Hub(v)
    try:        # attachments are copies made for sending; a month later nothing needs them
        for old in ATTACH.glob("*"):
            if time.time() - old.stat().st_mtime > 30 * 86400:
                old.unlink()
    except OSError:
        pass
    try:        # the opening instruction of an agent is read once, when it starts
        for old in STARTS.glob("*.txt"):
            if time.time() - old.stat().st_mtime > 86400:
                old.unlink()
    except OSError:
        pass
    try:        # claim the port before starting any background work: a second copy must do nothing at all
        server = ThreadingHTTPServer(("127.0.0.1", port), handler(hub, port))
    except OSError as e:
        print(f"vibe page: port {port} is already in use ({e.strerror}); not starting a second server", flush=True)
        return
    server.daemon_threads = True
    hub.ghostty = GhosttyWatch(v)
    v.ghostty_terms = lambda: dict(hub.ghostty.terms)     # the agent list reads the last answer instead of asking Ghostty itself
    threading.Thread(target=hub.ghostty.loop, args=(hub,), daemon=True).start()
    threading.Thread(target=hub.worker, daemon=True).start()
    threading.Thread(target=hub.queue_loop, daemon=True).start()
    threading.Thread(target=hub.watch_loop, daemon=True).start()
    threading.Thread(target=hub.remember_loop, daemon=True).start()
    threading.Thread(target=hub.slack_loop, daemon=True).start()
    threading.Thread(target=hub.desk_loop, daemon=True).start()
    threading.Thread(target=hub.brain_loop, daemon=True).start()
    threading.Thread(target=hub.account_loop, daemon=True).start()
    threading.Thread(target=hub.spend_loop, daemon=True).start()
    try:        # the command-line helper finds this server through here; readable by this user only
        KEY.write_text(json.dumps({"port": port, "token": hub.token}))
        os.chmod(KEY, 0o600)
    except OSError as e:
        print(f"could not write the key for agentctl: {e!r}", flush=True)
    print(f"vibe page on http://127.0.0.1:{port}/", flush=True)
    server.serve_forever()
