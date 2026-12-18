"""What the agents on this Mac have spent: today, in the last hour, the last 5 hours and the last 7 days.

The one place prices live. Claude Code writes the tokens of every model reply into its conversation files
(`<account home>/projects/<folder>/<session>.jsonl`, and each helper's own file under
`<session>/subagents/`). Nothing there is in dollars, so this module prices the tokens at list price.

How the tokens are counted (the traps are recorded in the memory note on transcript cost counting):
- One reply is written on several lines that share one `message.id`. In a helper's file the first line holds
  only partial usage and the last line the full one, so a reply is counted once, with its LAST line.
- Only the top-level usage fields are summed (never `usage.iterations`, which repeats them).
- Cache writes cost 1.25x input (5 minutes) or 2x (1 hour); cache reads a fraction set per model.
- A reply copied into another file (a conversation reopened as a copy) keeps its id: counted once.

Codex and Gemini write token counts but this module has no list price for their models, so for them it counts
tokens only and says so; it never makes a dollar figure up.

Reading is incremental: each file is remembered by its position, and a long file seen for the first time is
entered by a binary search on its time stamps, so the 7-day window never means reading whole multi-gigabyte
files. `Tally.scan()` is meant to run in a background thread; `Tally.summary()` only reads what it built.
"""
import collections
import glob
import json
import os
import re
import threading
import time
from datetime import datetime

WINDOW = 7 * 86400          # the longest span anything here reports on ("the last 7 days")
FIVE_H = 5 * 3600           # the window Claude plans meter usage on
RATE_SPAN = 30 * 60         # "dollars per hour right now" is the last 30 minutes, doubled

# List prices, dollars per million tokens: (input, output, cache read as a share of input).
# From platform.claude.com/docs/en/about-claude/pricing, fetched 2026-11-30 / 2026-12-01.
PRICES = {
    "fable-5-2": (8, 40, 0.025), "mythos-5-2": (8, 40, 0.025),
    "fable-5-1": (10, 50, 0.025), "mythos-5-1": (10, 50, 0.025),
    "fable-5": (10, 50, 0.1), "mythos-5": (10, 50, 0.1),
    "opus-5-5": (4, 20, 0.05), "opus-5": (5, 25, 0.1),
    "opus-4-8": (5, 25, 0.1), "opus-4-7": (5, 25, 0.1), "opus-4-6": (5, 25, 0.1), "opus-4-5": (5, 25, 0.1),
    "opus-4-1": (15, 75, 0.1), "opus-4": (15, 75, 0.1),
    "sonnet-5-5": (2, 10, 0.05), "sonnet-5": (2, 10, 0.1), "sonnet-4-6": (3, 15, 0.1), "sonnet-4-5": (3, 15, 0.1),
    "sonnet-4": (3, 15, 0.1),
    "haiku-5-5": (0.10, 0.50, 0.1), "haiku-4-5": (1, 5, 0.1),
}
LONG = {"haiku-5-5": (100_000, (0.50, 2.50))}            # prompts over this many tokens pay these prices instead
FAST = {"fable-5-2": 2.0, "mythos-5-2": 2.0, "opus-5-5": 2.0, "opus-5": 2.0}   # fast mode: input and output at twice the price
NO_GEO = {"opus-4-5", "opus-4-1", "opus-4", "sonnet-4-5", "sonnet-4", "haiku-4-5"}  # older than 4.6: no US-only surcharge
US_ONLY = 1.1                # inference_geo "us"
WEB_SEARCH = 10 / 1000       # dollars per search


def model_key(mid):
    """claude-opus-5-5[1m] / claude-sonnet-4-5-20250929 -> opus-5-5 / sonnet-4-5; '' for anything else."""
    m = re.sub(r"\[.*?\]", "", str(mid or "")).strip().lower()
    m = re.sub(r"-\d{8}$", "", m)
    m = m[7:] if m.startswith("claude-") else m
    return m if m in PRICES else ""


def tokens_of(u):
    """All the tokens one reply used: what a plan meters, priced or not."""
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))


def price(model, u):
    """Dollars for one Claude reply's usage at list price, or None when the model has no price here."""
    key = model_key(model)
    if not key:
        return None
    inp, out, hit = PRICES[key]
    n_in, n_out = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
    n_read, n_write = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    w1h = int(cc.get("ephemeral_1h_input_tokens") or 0)
    w5m = int(cc.get("ephemeral_5m_input_tokens") or 0)
    if w1h + w5m != n_write:          # no breakdown (or an odd one): the rest is priced as the 5-minute kind
        w5m = max(0, n_write - w1h)
    if key in LONG and n_in + n_read + n_write > LONG[key][0]:
        inp, out = LONG[key][1]
    if str(u.get("speed") or "") == "fast" and key in FAST:
        inp, out = inp * FAST[key], out * FAST[key]
    usd = (n_in * inp + w5m * inp * 1.25 + w1h * inp * 2 + n_read * inp * hit + n_out * out) / 1e6
    if str(u.get("inference_geo") or "") == "us" and key not in NO_GEO:
        usd *= US_ONLY
    stu = u.get("server_tool_use") if isinstance(u.get("server_tool_use"), dict) else {}
    usd += int(stu.get("web_search_requests") or 0) * WEB_SEARCH
    return usd


def stamp(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def midnight(now=None):
    """Local midnight at the start of today (or of the day `now` falls in)."""
    t = time.localtime(now if now is not None else time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


TS = re.compile(rb'"timestamp":"([^"]+)"')


def line_time(raw):
    m = TS.search(raw[:4000]) or TS.search(raw)
    return stamp(m.group(1).decode("ascii", "replace")) if m else None


def seek_time(f, size, since):
    """A byte position at a line start, at or before the first line written at `since` or later. Binary search
    on the lines' time stamps; never far past where it should be, at worst a little before it."""
    lo, hi = 0, size
    while hi - lo > 256 * 1024:
        mid = (lo + hi) // 2
        f.seek(mid)
        f.readline()                       # the rest of a line cut in the middle
        t, pos = None, f.tell()
        for _ in range(200):
            raw = f.readline()
            if not raw:
                break
            t = line_time(raw)
            if t is not None:
                break
        if t is None or pos >= size:
            hi = mid
        elif t < since:
            lo = mid
        else:
            hi = mid
    if lo:
        f.seek(lo)
        f.readline()
        lo = f.tell()
    return lo


class File:
    __slots__ = ("path", "acct", "engine", "sid", "helper", "offset", "ino", "headless", "ids", "seen_total", "cwd")

    def __init__(self, path, acct, engine, sid, helper):
        self.path, self.acct, self.engine, self.sid, self.helper = path, acct, engine, sid, helper
        self.offset, self.ino, self.headless, self.cwd = 0, None, None, ""
        self.ids = {}                      # message id -> (when, dollars, tokens): this file's replies inside the window
        self.seen_total = None             # Codex: the running token total last seen


class Tally:
    """Spend of every agent conversation on this Mac, by session, kept current by scan()."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.files = {}                    # path -> File
        self.owner = {}                    # message id -> path of the file it is counted in (first seen wins)
        self.extra = collections.deque(maxlen=5000)   # (when, account id, key, dollars): spend with no conversation file (the manager's reads)
        self.scanned_at = 0.0
        self.took = 0.0

    # ---------------------------------------------------------------- finding the files
    def found(self, accounts):
        """(path, account id, engine, session id, is a helper) for every conversation file changed in the window."""
        since = self.clock() - WINDOW
        out = []
        for acc in accounts:
            home, eng = acc.get("home") or "", acc.get("engine")
            if eng == "claude":
                base = os.path.join(home, "projects")
                pats = [os.path.join(base, "*", "*.jsonl"), os.path.join(base, "*", "*", "subagents", "**", "*.jsonl")]
            elif eng == "codex":
                pats = [os.path.join(home, "sessions", "*", "*", "*", "rollout-*.jsonl")]
            elif eng == "gemini":
                h = home.rstrip("/")
                data = h if os.path.basename(h) == ".gemini" else os.path.join(h, ".gemini")      # as engines/gemini.py data()
                pats = [os.path.join(data, "tmp", "*", "chats", "*.jsonl"), os.path.join(data, "tmp", "*", "chats", "*", "*.jsonl")]
            else:
                continue
            for pat in pats:
                for p in glob.glob(pat, recursive="**" in pat):
                    try:
                        if os.path.getmtime(p) < since:
                            continue
                    except OSError:
                        continue
                    out.append((p,) + self.who(p, acc, eng))
        return out

    @staticmethod
    def who(path, acc, eng):
        """(account id, engine, session id, is a helper) for one conversation file."""
        name = os.path.basename(path)[:-6]
        if eng == "claude":
            parts = path.split(os.sep)
            if "subagents" in parts:
                return acc["id"], eng, parts[parts.index("subagents") - 1], True
            return acc["id"], eng, name, False
        if eng == "codex":
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", name)
            return acc["id"], eng, m.group(1) if m else name, False
        parent = os.path.basename(os.path.dirname(path))
        if parent != "chats":              # a Gemini helper's run, in chats/<session id>/
            return acc["id"], eng, parent, True
        return acc["id"], eng, name, False

    # ---------------------------------------------------------------- reading
    def scan(self, accounts):
        """Read whatever was added to every conversation file since the last scan. Safe to call every few seconds."""
        t0 = self.clock()
        since = t0 - WINDOW
        for path, acct, eng, sid, helper in self.found(accounts):
            f = self.files.get(path)
            if f is None:
                f = self.files[path] = File(path, acct, eng, sid, helper)
            try:
                self.read(f, since)
            except Exception as e:      # one odd file must not stop the rest
                print(f"spend: {os.path.basename(path)}: {e!r}", flush=True)
        self.prune(since)
        self.scanned_at, self.took = self.clock(), self.clock() - t0

    def read(self, f, since):
        try:
            s = os.stat(f.path)
        except OSError:
            return
        if f.ino != s.st_ino or s.st_size < f.offset:      # a new file, or one replaced or cut shorter: read it again
            with self.lock:
                for mid in f.ids:
                    if self.owner.get(mid) == f.path:
                        del self.owner[mid]
                f.ids, f.offset, f.ino, f.seen_total = {}, 0, s.st_ino, None
        if s.st_size == f.offset:
            return
        with open(f.path, "rb") as fh:
            if f.offset == 0 and s.st_size > 4 * 1024 * 1024:
                head = fh.read(200_000)
                self.learn(f, head)
                f.offset = seek_time(fh, s.st_size, since - 3600)
            fh.seek(f.offset)
            while True:
                chunk = fh.read(2 * 1024 * 1024)
                if not chunk:
                    break
                end = chunk.rfind(b"\n") + 1
                while not end:                 # one line longer than the chunk: read on to its end
                    more = fh.read(2 * 1024 * 1024)
                    if not more:
                        break                  # a line still being written: wait for the rest
                    chunk += more
                    end = chunk.rfind(b"\n") + 1
                if not end:
                    break
                self.lines(f, chunk[:end], since)
                f.offset += end
                fh.seek(f.offset)

    def learn(self, f, head):
        """What kind of run a Claude file is: one with no window ('sdk-cli', a headless run) or a person's session."""
        for raw in head.split(b"\n")[:200]:
            if b'"entrypoint"' in raw:
                m = re.search(rb'"entrypoint":"([^"]+)"', raw)
                if m:
                    f.headless = m.group(1).startswith(b"sdk")
                    return

    def lines(self, f, data, since):
        if f.engine == "claude":
            if f.headless is None:
                self.learn(f, data[:400_000])
            for raw in data.split(b"\n"):
                if b'"usage"' in raw and b'"type":"assistant"' in raw:
                    self.claude_line(f, raw, since)
        elif f.engine == "codex":
            for raw in data.split(b"\n"):
                if b'"token_count"' in raw:
                    self.codex_line(f, raw, since)
        elif f.engine == "gemini":
            for raw in data.split(b"\n"):
                if b'"tokens"' in raw:
                    self.gemini_line(f, raw, since)

    def count(self, f, mid, at, usd, tokens):
        """Count one reply (or replace its earlier count: the last line of a reply holds its full usage)."""
        if at is None or at < since_of(self.clock()):
            return
        with self.lock:
            owner = self.owner.get(mid)
            if owner is not None and owner != f.path:
                return                          # the same reply copied into another conversation
            self.owner[mid] = f.path
            f.ids[mid] = (at, usd, tokens)

    def claude_line(self, f, raw, since):
        try:
            e = json.loads(raw)
        except ValueError:
            return
        if e.get("type") != "assistant":
            return
        msg = e.get("message") or {}
        u = msg.get("usage")
        if not isinstance(u, dict) or str(msg.get("model") or "").startswith("<"):
            return
        if not f.cwd and e.get("cwd"):
            f.cwd = str(e["cwd"])
        at = stamp(e.get("timestamp"))
        if at is None or at < since:
            return
        mid = msg.get("id") or e.get("requestId") or e.get("uuid")
        if not mid:
            return
        self.count(f, mid, at, price(msg.get("model"), u), tokens_of(u))

    def codex_line(self, f, raw, since):
        try:
            e = json.loads(raw)
        except ValueError:
            return
        p = e.get("payload") or {}
        if p.get("type") != "token_count":
            return
        info = p.get("info") or {}
        total = int((info.get("total_token_usage") or {}).get("total_tokens") or 0)
        last = int((info.get("last_token_usage") or {}).get("total_tokens") or 0)
        if f.seen_total is not None and total <= f.seen_total:
            return                              # the same count written again
        f.seen_total = total
        at = stamp(e.get("timestamp"))
        if at is None or at < since or not last:
            return
        self.count(f, f"{f.path}:{total}", at, None, last)

    def gemini_line(self, f, raw, since):
        try:
            m = json.loads(raw)
        except ValueError:
            return
        t = m.get("tokens")
        if not isinstance(t, dict) or not m.get("id"):
            return
        at = stamp(m.get("timestamp"))
        if at is None or at < since:
            return
        n = int(t.get("total") or 0) or sum(int(t.get(k) or 0) for k in ("input", "output", "thoughts", "tool"))
        self.count(f, f"{f.sid}:{m['id']}", at, None, n)      # a later line with the same id replaces the message

    def prune(self, since):
        with self.lock:
            for path, f in list(self.files.items()):
                old = [k for k, v in f.ids.items() if v[0] < since]
                for k in old:
                    del f.ids[k]
                    if self.owner.get(k) == path:
                        del self.owner[k]
                if not f.ids and not os.path.exists(path):
                    del self.files[path]

    def add(self, acct, key, usd, at=None):
        """Spend that has no conversation file: the manager's own reading runs (they keep no transcript)."""
        with self.lock:
            self.extra.append((at if at is not None else self.clock(), acct, key, float(usd or 0)))

    # ---------------------------------------------------------------- what it adds up to
    def sessions(self, now=None):
        """{(account, session): {"today", "hour", "rate", "five", "week", "tok_today", "tok_five", "tok_week",
        "helpers_today", "unpriced", "headless", "engine"}} from what has been read so far."""
        now = self.clock() if now is None else now
        day, hour, rate, five = midnight(now), now - 3600, now - RATE_SPAN, now - FIVE_H
        out = {}
        with self.lock:
            files = list(self.files.values())
            snap = [(f, list(f.ids.values())) for f in files]
            extra = list(self.extra)
        for f, rows in snap:
            if not rows:
                continue
            s = out.setdefault((f.acct, f.sid), blank(f.engine))
            if not f.helper:
                s["headless"] = bool(f.headless)
                s["cwd"] = f.cwd or s["cwd"]
            for at, usd, tok in rows:
                if at > now:
                    continue
                d = usd or 0.0
                if usd is None:
                    s["unpriced"] += tok
                s["week"] += d
                s["tok_week"] += tok
                if at >= five:
                    s["five"] += d
                    s["tok_five"] += tok
                if at >= day:
                    s["today"] += d
                    s["tok_today"] += tok
                    if f.helper:
                        s["helpers_today"] += d
                if at >= hour:
                    s["hour"] += d
                if at >= rate:
                    s["rate"] += d
        for at, acct, key, usd in extra:
            if at > now or at < now - WINDOW:
                continue
            s = out.setdefault((acct, key), blank("claude"))
            s["week"] += usd
            if at >= five:
                s["five"] += usd
            if at >= day:
                s["today"] += usd
            if at >= hour:
                s["hour"] += usd
            if at >= rate:
                s["rate"] += usd
        return out


def since_of(now):
    return now - WINDOW


def blank(engine):
    return {"today": 0.0, "hour": 0.0, "rate": 0.0, "five": 0.0, "week": 0.0, "tok_today": 0, "tok_five": 0, "tok_week": 0,
            "helpers_today": 0.0, "unpriced": 0, "headless": False, "engine": engine, "cwd": ""}


# ---------------------------------------------------------------- the view, and when to tell him
def per_hour(stats):
    """Dollars per hour right now: the last 30 minutes, doubled."""
    return stats["rate"] * 3600 / RATE_SPAN


def summarize(sess, named, accounts, now=None):
    """What the page shows. `named(key, stats)` gives {"title", "pid", "sid", "open", "group"} for a session key
    (rows with the same "group" are added together, e.g. every run with no window in one folder).
    `accounts` is [{"id", "name", "engine", "agents"}]."""
    now = time.time() if now is None else now
    groups = {}
    for key, st in sess.items():
        who = named(key, st)
        g = groups.setdefault(who.get("group") or key, dict(who, today=0.0, hour=0.0, rate=0.0, helpers=0.0, tokens=0, priced=True, account=key[0]))
        g["today"] += st["today"]
        g["hour"] += st["hour"]
        g["rate"] += st["rate"]
        g["helpers"] += st["helpers_today"]
        g["tokens"] += st["tok_today"]
        g["priced"] = g["priced"] and not st["unpriced"]
        if who.get("open"):
            g.update(open=True, pid=who.get("pid"), sid=who.get("sid"), title=who.get("title"))
    rows = [dict(g, per_hour=round(g["rate"] * 3600 / RATE_SPAN, 4), today=round(g["today"], 4), hour=round(g["hour"], 4),
                 helpers=round(g["helpers"], 4)) for g in groups.values()]
    for r in rows:
        r.pop("rate", None)
        r.pop("group", None)
    today = sum(st["today"] for st in sess.values())
    rate = sum(st["rate"] for st in sess.values()) * 3600 / RATE_SPAN
    end = midnight(now) + 86400
    hot = sorted((r for r in rows if r["per_hour"] >= 0.01), key=lambda r: -r["per_hour"])[:3]
    plans = []
    for acc in accounts:
        mine = [st for (aid, _), st in sess.items() if aid == acc["id"]]
        priced = acc.get("engine") == "claude"
        plans.append({"id": acc["id"], "name": acc["name"], "engine": acc.get("engine"), "agents": acc.get("agents", 0),
                      "priced": priced,
                      "today": round(sum(st["today"] for st in mine), 2) if priced else None,
                      "five": round(sum(st["five"] for st in mine), 2) if priced else None,
                      "week": round(sum(st["week"] for st in mine), 2) if priced else None,
                      "tok_today": sum(st["tok_today"] for st in mine), "tok_five": sum(st["tok_five"] for st in mine),
                      "tok_week": sum(st["tok_week"] for st in mine)})
    least = ""
    if len(plans) > 1:
        least = min(plans, key=lambda p: p["tok_five"])["id"]      # tokens: the one measure every engine has
    return {"today": round(today, 2), "per_hour": round(rate, 2), "projected": round(today + rate * max(0, end - now) / 3600, 2),
            "top": hot, "agents": sorted((r for r in rows if r["today"] >= 0.005 or r["tokens"]), key=lambda r: -r["today"]),
            "plans": plans, "least": least, "at": now}


def cross_time(today, per_hour_, limit, now):
    """When, at this pace, today's spend passes the limit (seconds since 1970), or None if not before midnight."""
    if per_hour_ <= 0 or today >= limit:
        return None
    at = now + (limit - today) / per_hour_ * 3600
    return at if at < midnight(now) + 86400 else None


def money(n):
    return f"${n:,.0f}" if n >= 100 else f"${n:,.2f}" if n >= 0.01 or n <= 0 else "under $0.01"


def clock(t):
    return time.strftime("%-I:%M %p", time.localtime(t)).lower()


def check(view, cfg, told, now=None, only=""):
    """The alerts that are due now, each once: [{"key", "text", "push", "sids", "level"}]. `told` is the set of
    keys already raised (it is changed here: an agent whose hour cools down to half the amount can be raised again).
    `cfg`: {"limit": dollars or None, "warn": warn on pace, "hot": dollars an hour for one agent, or None}.
    `only`: a test copy's name prefix; then only its own agents count as hot."""
    now = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    out = []
    limit, hot = cfg.get("limit"), cfg.get("hot")
    top = ", ".join(f"{r['title']} {money(r['per_hour'])}/h" for r in view["top"]) or "none"
    if limit:
        if view["today"] >= limit and f"over:{day}" not in told:
            told.add(f"over:{day}")
            out.append({"key": f"over:{day}", "level": "over", "sids": [r.get("sid") for r in view["top"] if r.get("sid")],
                        "text": f"Today's spend has passed your {money(limit)} daily limit: {money(view['today'])} so far, "
                                f"{money(view['per_hour'])} an hour right now (last 30 minutes). Spending most right now: {top}.",
                        "push": f"Spend {money(view['today'])} today: past your {money(limit)} limit"})
        elif cfg.get("warn", True) and view["today"] < limit and f"pace:{day}" not in told and f"over:{day}" not in told:
            at = cross_time(view["today"], view["per_hour"], limit, now)
            if at:
                told.add(f"pace:{day}")
                out.append({"key": f"pace:{day}", "level": "pace", "sids": [r.get("sid") for r in view["top"] if r.get("sid")],
                            "text": f"At {money(view['per_hour'])} an hour (the last 30 minutes), today's spend would pass your {money(limit)} "
                                    f"daily limit around {clock(at)}. {money(view['today'])} so far. Spending most right now: {top}.",
                            "push": f"Spend pace: {money(limit)} limit by about {clock(at)}"})
    if hot:
        for r in view["agents"]:
            k = f"hot:{r.get('sid') or r['title']}:{day}"
            if only and not str(r["title"]).startswith(only):
                continue
            if r["hour"] >= hot and k not in told:
                told.add(k)
                helpers = f", {money(r['helpers'])} of today's by its helpers" if r["helpers"] >= 0.01 else ""
                out.append({"key": k, "level": "hot", "sids": [r["sid"]] if r.get("sid") else [],
                            "text": f"{r['title']} spent {money(r['hour'])} in the last hour, over your {money(hot)} an hour for one agent. "
                                    f"Right now it is at {money(r['per_hour'])} an hour; {money(r['today'])} today{helpers}.",
                            "push": f"{r['title']}: {money(r['hour'])} in the last hour"})
            elif r["hour"] < hot / 2 and k in told:
                told.discard(k)             # it cooled down: a new burst is a new event
    return out


def by_hand(path, start, end=None):
    """Dollars and replies in one Claude conversation file between two times, read whole and simply: the check
    the tally is compared against (last line of each reply id wins)."""
    seen = {}
    with open(path, "rb") as fh:
        for raw in fh:
            if b'"usage"' not in raw or b'"type":"assistant"' not in raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            msg = e.get("message") or {}
            at = stamp(e.get("timestamp"))
            if e.get("type") != "assistant" or not isinstance(msg.get("usage"), dict) or at is None or at < start or (end and at >= end):
                continue
            if str(msg.get("model") or "").startswith("<"):
                continue
            seen[msg.get("id")] = price(msg.get("model"), msg["usage"]) or 0.0
    return sum(seen.values()), len(seen)
