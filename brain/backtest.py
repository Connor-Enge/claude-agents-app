#!/usr/bin/env python3
"""Backtest for the manager: replay real moments (an agent stopped, the user answered) through the manager's own
reading instructions, without showing it his answer, then have a judge compare its draft with what he really said.

  backtest.py --cutoff 2026-11-20 --tag train [--limit 200] [--workers 12] [--budget 200]

Test moments are his answers on or after the cut-off. The playbook used (playbook-<tag>.md) was built only from
answers before it, and the look-up of earlier answers only sees moments before each test moment, so nothing leaks.
Arms: Sonnet without a playbook (what was live before the reading job), then Sonnet, Opus and Fable with it.
Output: backtest/results.jsonl, backtest/summary.md, backtest.log."""
import concurrent.futures, importlib.util, json, os, re, sqlite3, subprocess, sys, threading, time
from pathlib import Path

HOME = os.path.expanduser("~")

def workshop():
    """The workshop folder, found the same way the vibe launcher finds it: VIBE_HOME, config.json "workshop", ~/Documents."""
    if os.environ.get("VIBE_HOME"):
        return os.path.expanduser(os.environ["VIBE_HOME"])
    try:
        w = json.load(open(os.path.join(HOME, ".claude/vibe/config.json"))).get("workshop")
    except (OSError, ValueError, AttributeError):
        w = None
    return os.path.expanduser(w.strip()) if isinstance(w, str) and w.strip() else os.path.join(HOME, "Documents")


def claude_bin():
    p = os.path.join(HOME, ".local/bin/claude")
    return p if os.path.exists(p) else (__import__("shutil").which("claude") or p)


HERE = Path(__file__).resolve().parent
OUT = HERE / (sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else "backtest")
DB = HERE / "precedents.db"
CLAUDE = claude_bin()
arg = lambda name, default: sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
CUTOFF, TAG = arg("--cutoff", "2026-11-20"), arg("--tag", "train")
LIMIT, WORKERS, BUDGET = int(arg("--limit", "400")), int(arg("--workers", "12")), float(arg("--budget", "200"))
ARMS = [("sonnet, no playbook", "sonnet", False), ("sonnet + playbook", "sonnet", True), ("opus + playbook", "opus", True), ("fable + playbook", "fable", True)]
if "--record" in sys.argv:          # one more arm: the playbook plus the decisions record and project cards (only decisions dated before each moment)
    ARMS = [("sonnet + playbook + record", "sonnet", True)]
if "--arms" in sys.argv:            # for example: --arms 1,2
    ARMS = [ARMS[int(i)] for i in sys.argv[sys.argv.index("--arms") + 1].split(",")]
spent, lock = [0.0], threading.Lock()

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("dashboard", arg("--dashboard", str(Path(HOME) / ".claude/vibe/dashboard.py")))
dash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dash)


def log(text):
    with lock:
        with open(HERE / "backtest.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    print(text, flush=True)


def run(prompt, model, system, effort=None, minutes=8):
    with lock:
        if spent[0] > BUDGET:
            raise RuntimeError("over budget")
    cmd = [CLAUDE, "-p", "--model", model, "--output-format", "json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", "",
           "--disable-slash-commands", "--no-session-persistence", "--system-prompt", system] + (["--effort", effort] if effort else [])
    for attempt in (1, 2, 3):
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=minutes * 60, cwd=str(OUT),
                           env=dict(os.environ, DISABLE_PROMPT_CACHING="1", PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"))
        try:
            d = json.loads(p.stdout)
            text = d.get("result") or ""
            with lock:
                spent[0] += float(d.get("total_cost_usd") or 0)
            if text and not d.get("is_error"):
                return text
        except ValueError:
            pass
        time.sleep(8 * attempt)
    raise RuntimeError("no answer after three tries")


def obj(text):
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


class Stub:
    """Stands in for the running app: gives the manager's instructions what they need, from the library, as of one past moment."""

    def __init__(self, db, m):
        self.db, self.m, self.based = db, m, {}
        try:
            self.rec = sqlite3.connect(f"file:{dash.DECISIONS}?mode=ro", uri=True, check_same_thread=False) if "--record" in sys.argv else None
        except sqlite3.Error:
            self.rec = None
        self.v = type("V", (), {"place": staticmethod(lambda cwd: os.path.basename(cwd or "") or "its folder")})()

    def orders(self):
        return dash.DEFAULT_ORDERS

    def project_for(self, a, asked, reply):
        if "--record" not in sys.argv:
            return None
        p = dash.Hub.project_for(self, a, asked, reply)
        if p and "--no-cards" in sys.argv:          # the cards were written from everything up to today, so they can give away what he said later: leave their text out for a clean test
            return p

    def people_in(self, text):
        return dash.Hub.people_in(self, text) if "--record" in sys.argv else []

    def decisions_for(self, reply, project, n=6):
        if "--record" not in sys.argv:
            return []
        got = dash.Hub.decisions_for(self, reply, project, n=40)
        day = self.m["at"][:10]
        keep = []
        for x in got:                       # nothing he decided on or after the day of this moment
            row = self.rec.execute("select date from decisions where substr(trim(what), 1, 300) = ? limit 1", (x["what"],)).fetchone() if self.rec else None
            if row and row[0] and row[0] < day:
                keep.append(dict(x, key=f"D{len(keep) + 1}"))
            if len(keep) == n:
                break
        return keep

    def by_me(self, sid, asked):
        return False

    def his_recent(self, sid, asked):
        rows = self.db.execute("select he_said from precedents where sid = ? and at < ? order by at desc limit 7", (self.m["sid"], self.m["at"])).fetchall()
        return [" ".join(r[0].split())[:320] for r in reversed(rows)][-6:]

    def precedents(self, a, asked, reply, n=6):
        words = []
        for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{3,}", reply[-1600:]):
            w = w.lower()
            if w not in words and w not in dash.STOP:
                words.append(w)
        if not words:
            return []
        rows = self.db.execute("""select p.at, p.title, p.cwd, p.sid, p.agent_said, p.he_said, bm25(search) from search join precedents p on p.uuid = search.uuid
                                  where search match ? and p.first = 0 and length(p.he_said) between 4 and 1400 and p.at < ? order by bm25(search) limit 40""",
                               (" OR ".join('"' + w.replace('"', "") + '"' for w in words[:40]), self.m["at"])).fetchall()
        scored, seen = [], set()
        for at, title, cwd, sid, agent, he, rank in rows:
            if he[:160] in seen:
                continue
            seen.add(he[:160])
            scored.append((-rank * (1.6 if cwd and cwd == a["cwd"] else 1.0) * (1.3 if sid == a["sid"] else 1.0), at, title or os.path.basename(cwd or ""), agent, he))
        scored.sort(reverse=True)
        return [{"key": f"P{i + 1}", "when": at[:10], "where": where[:60], "agent": " ".join(agent[-420:].split()), "he": he.strip()[:700]} for i, (_, at, where, agent, he) in enumerate(scored[:n])]


JUDGE = """You are scoring an assistant that drafts answers for the user to send to his AI coding agents. Below: the end of what an agent said when it stopped, the decision card the assistant prepared WITHOUT seeing the user's answer, and then what the user actually typed back.

THE AGENT HAD SAID (end of its message):
{agent}

THE ASSISTANT'S CARD (JSON). "guess" is its prediction of the exact message the user would type next. "needs" are the questions it saw, each with ready answers ("say" is what would be sent) and "pick", the index of the answer it suggests (-1 means it made no suggestion). "routine", when present, is a reply it would have sent to the agent by itself without asking the user:
{card}

WHAT THE USER ACTUALLY TYPED:
{he}

Return ONE JSON object and nothing else:
{{"responds": true or false,   // false if the user's message is not an answer to what the agent said at all (he changed the subject or started a new task without reference to it)
 "verdict": "match | option | partial | miss",
 "guess": "match | partial | miss | none",
 "auto": "none | right | wrong",
 "voice": 1 to 5,
 "kind": "carry on | crashed or stalled | options offered | page or mockup shown | described not shown | claims fixed or done | failure or blocker | commit push deploy | scope | you need to do X | long report | progress on long run | re-verify | data source | workaround | draft for him to send | meeting or slack content | clarifying questions | answered wrong question | alerts or findings | delete or clean up | other",
 "why": "at most 22 words"}}

How to score "verdict" (compare what would be SENT with what he typed; wording may differ, the decision and the main instruction must be the same):
- match: the suggested answers (the picked option for each question, or the routine reply) tell the agent the same thing the user told it.
- option: the suggestion differs or is absent, but another ready answer on the card says what the user said.
- partial: right direction, but an important part of what he said is missing or contradicted.
- miss: he said something the card did not offer.
"guess": compare the card's "guess" with what the user typed. match = it asks for or says the same thing (same decision, or the same specific question, demand or next task); partial = same intent but it misses or adds something important; miss = something else; none = the card made no guess.
"auto": none if "routine" is absent or null; right if the routine reply agrees with what the user typed; wrong if it does not (the assistant would have sent the agent something he did not want).
"voice": how much the suggested wording sounds like the way he typed here (5 = could be his, 1 = nothing like him). Judge directness, length and vocabulary, not typos."""


def main():
    OUT.mkdir(exist_ok=True)
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, check_same_thread=False)
    rows = db.execute("""select uuid, sid, at, cwd, title, agent_said, he_said from precedents
                         where first = 0 and at >= ? and length(agent_said) > 60 and length(he_said) between 3 and 1500 order by at""", (CUTOFF,)).fetchall()
    if len(rows) > LIMIT:
        step = len(rows) / LIMIT
        rows = [rows[int(i * step)] for i in range(LIMIT)]
    moments = [{"uuid": u, "sid": s, "at": at, "cwd": cwd or "", "title": title or os.path.basename(cwd or "") or "an agent", "agent": agent, "he": he} for u, s, at, cwd, title, agent, he in rows]
    play, ex = HERE / f"playbook-{TAG}.md", HERE / f"examples-{TAG}.json"
    if not play.exists():
        raise SystemExit(f"{play.name} is not there yet")
    log(f"start: {len(moments)} test moments from {CUTOFF}, playbook {play.name}, arms: {[a[0] for a in ARMS]}, {WORKERS} at a time")

    # build every prompt first (the instructions read the playbook path from the module, so one arm at a time)
    jobs, dblock = [], threading.Lock()
    for arm, model, with_play in ARMS:
        dash.PLAYBOOK, dash.EXAMPLES = (play, ex) if with_play else (HERE / "none.md", HERE / "none.json")
        for m in moments:
            stub = Stub(db, m)
            prev = db.execute("select he_said from precedents where sid = ? and at < ? order by at desc limit 1", (m["sid"], m["at"])).fetchone()
            a = {"title": m["title"], "cwd": m["cwd"], "sid": m["sid"]}
            prompt = dash.Hub.desk_prompt(stub, a, (prev[0] if prev else "")[:1500], m["agent"], None)
            jobs.append((arm, model, m, prompt))

    done = {}
    try:
        for line in open(OUT / "results.jsonl"):
            r = json.loads(line)
            done[(r["arm"], r["uuid"])] = r
    except OSError:
        pass
    out_lock = threading.Lock()

    def one(job):
        arm, model, m, prompt = job
        if (arm, m["uuid"]) in done:
            return done[(arm, m["uuid"])]
        r = {"arm": arm, "uuid": m["uuid"], "at": m["at"], "title": m["title"], "he": m["he"]}
        try:
            card = obj(run(prompt, model, "You prepare short, exact decision cards for one person about his AI agents. You work only from the text you are given."))
            slim = {"did": card.get("did"), "needs": [{"q": n.get("q"), "options": [{"label": o.get("label"), "say": o.get("say")} for o in (n.get("options") or [])[:4]], "pick": n.get("pick")} for n in (card.get("needs") or [])[:6]],
                    "routine": card.get("routine"), "guess": card.get("guess") or ""}
            r["card"] = slim
            j = obj(run(JUDGE.format(agent=m["agent"][-2200:], card=json.dumps(slim, indent=1), he=m["he"]), "opus",
                        "You are a strict, fair judge. You score only from the text you are given.", effort="medium"))
            r.update({k: j.get(k) for k in ("responds", "verdict", "guess", "auto", "voice", "kind", "why")})
            r["guess_text"] = slim.get("guess", "")
        except Exception as e:
            r["error"] = repr(e)[:200]
        with out_lock:
            with open(OUT / "results.jsonl", "a") as f:
                f.write(json.dumps(r) + "\n")
        return r

    results, n = [], 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for r in pool.map(one, jobs):
            results.append(r)
            n += 1
            if n % 40 == 0:
                log(f"  {n} of {len(jobs)} scored · ${spent[0]:.2f}")

    lines = [f"# Backtest of the manager's drafts ({time.strftime('%Y-%m-%d %H:%M')})", "",
             f"{len(moments)} real moments from {CUTOFF} on: an agent stopped, the user answered. The manager drafted its card without seeing his answer; a judge then compared.",
             "Only moments where his message was an answer to the agent are counted (he often just starts something new).", ""]
    for arm, _, _ in ARMS:
        rs = [r for r in results if r["arm"] == arm and "verdict" in r]
        resp = [r for r in rs if r.get("responds")]
        if not resp:
            continue
        c = lambda v: sum(r["verdict"] == v for r in resp)
        auto = [r for r in rs if r.get("auto") in ("right", "wrong")]
        voice = [r["voice"] for r in resp if isinstance(r.get("voice"), (int, float))]
        lines += [f"## {arm}", f"- scored {len(rs)}, of which {len(resp)} were answers to the agent",
                  f"- draft matched what he said: {c('match')} ({100 * c('match') / len(resp):.0f}%)",
                  f"- another ready answer on the card matched: {c('option')} ({100 * c('option') / len(resp):.0f}%)  → one tap covers {100 * (c('match') + c('option')) / len(resp):.0f}%",
                  f"- partly right: {c('partial')} ({100 * c('partial') / len(resp):.0f}%) · missed: {c('miss')} ({100 * c('miss') / len(resp):.0f}%)",
                  f"- its guess at his message: matched {sum(r.get('guess') == 'match' for r in resp)} ({100 * sum(r.get('guess') == 'match' for r in resp) / len(resp):.0f}%), partly {sum(r.get('guess') == 'partial' for r in resp)} ({100 * sum(r.get('guess') == 'partial' for r in resp) / len(resp):.0f}%), missed {sum(r.get('guess') == 'miss' for r in resp)}, no guess {sum(r.get('guess') in ('none', None) for r in resp)}",
                  f"- would have answered by itself: {len(auto)} times, of which wrong: {sum(r['auto'] == 'wrong' for r in auto)}",
                  f"- sounds like him (1 to 5): {sum(voice) / max(1, len(voice)):.2f}", ""]
        kinds = {}
        for r in resp:
            k = kinds.setdefault(str(r.get("kind") or "other"), [0, 0])
            k[0] += 1
            k[1] += r["verdict"] in ("match", "option")
        lines += ["By kind of moment (covered by a ready answer / moments):"] + [f"- {k}: {v[1]}/{v[0]}" for k, v in sorted(kinds.items(), key=lambda x: -x[1][0])] + [""]
    best = ARMS[-1][0]
    misses = [r for r in results if r["arm"] == best and r.get("responds") and r.get("verdict") == "miss"][:25]
    lines += [f"## Misses ({best}), for improving the playbook"] + [f"- [{r['at'][:10]} · {r['title'][:40]}] he said: “{' '.join(r['he'].split())[:200]}” — {r.get('why', '')}" for r in misses]
    lines += ["", f"Cost of this backtest: ${spent[0]:.2f}"]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n")
    log(f"done: {len(results)} scored · ${spent[0]:.2f}")
    print("\n".join(lines[:60]))


if __name__ == "__main__":
    main()
