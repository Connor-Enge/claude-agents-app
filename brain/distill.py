#!/usr/bin/env python3
"""The one-time reading job for the manager's playbook: a model reads every answer the user typed to an agent
(with what the agent had just said) and the notes kept on his rules, and writes how he decides, by kind of moment.

  distill.py [--model opus] [--budget 12] [--notes <folder of notes>]

Steps: batches of moments are read separately (each returns evidence with quotes), then one run writes the playbook.
Every quoted example is checked against his real words afterwards; any that is not word-for-word his is removed.
Output beside this script: playbook.md (read by the manager), examples.json (the quotes it may cite), distill.log (cost of each run)."""
import concurrent.futures, glob, json, os, re, sqlite3, subprocess, sys, time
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
WORK = HERE / "work"
DB = HERE / "precedents.db"
# Claude Code keeps a project's notes under ~/.claude/projects/<its folder path with every / and space turned into ->/memory.
NOTES = Path(os.path.expanduser(sys.argv[sys.argv.index("--notes") + 1])) if "--notes" in sys.argv else \
    Path(HOME) / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(workshop())) / "memory"
MODEL = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "opus"
BUDGET = float(sys.argv[sys.argv.index("--budget") + 1]) if "--budget" in sys.argv else 12.0
CLAUDE = claude_bin()
arg = lambda name, default: sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
BEFORE = arg("--before", "")        # only moments before this date (for a playbook that has not seen the test moments)
TAG = arg("--tag", "")              # written as playbook-<tag>.md / examples-<tag>.json, leaving the live playbook alone
TAIL = int(arg("--tail", "900"))    # characters of the agent's words kept before each of his answers
EFFORT = arg("--effort", "medium")
WORKERS = int(arg("--workers", "3"))
BATCH = 265_000         # characters of moments per run
spent, lock = [0.0], __import__("threading").Lock()

ALWAYS = """The manager's fixed rule, which no pattern may loosen: it ALWAYS brings to the user anything that leaves his Mac (push, pull request, merge, deploy, publish, Slack, email) or deletes anything; whether a page, mockup or screen looks right (design sign-off); product and scope decisions; and anything resting on what was said in a meeting or in Slack. Everything in the playbook informs which answer it suggests and how the answer is worded. It never widens what the manager settles by itself."""


def log(text):
    with open(HERE / "distill.log", "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    print(text, flush=True)


def ask(name, prompt, minutes=20):
    """One model run with nothing loaded but the prompt (no tools, no connectors, no project files). Returns its text."""
    with lock:
        if spent[0] > BUDGET:
            raise SystemExit(f"stopped: ${spent[0]:.2f} spent, over the ${BUDGET:.0f} budget")
    name = f"{TAG}-{name}" if TAG else name
    (WORK / f"{name}.prompt.txt").write_text(prompt)
    p = subprocess.run([CLAUDE, "-p", "--model", MODEL, "--effort", EFFORT, "--output-format", "json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--tools", "", "--disable-slash-commands", "--no-session-persistence",
                        "--system-prompt", "You are a careful analyst of how one person makes decisions. You work only from the text you are given and you never invent a quote."],
                       input=prompt, capture_output=True, text=True, timeout=minutes * 60, cwd=str(WORK),
                       env=dict(os.environ, DISABLE_PROMPT_CACHING="1", PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"))
    try:
        d = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"{name}: no answer ({(p.stderr or p.stdout)[:300]})")
    cost = float(d.get("total_cost_usd") or 0)
    use = next(iter((d.get("modelUsage") or {}).items()), ("?", {}))
    with lock:
        spent[0] += cost
    log(f"{name}: ${cost:.2f} ({use[0]}, {use[1].get('inputTokens', 0):,} in, {use[1].get('outputTokens', 0):,} out) · total ${spent[0]:.2f}")
    text = (d.get("result") or "").strip()
    if d.get("is_error") or not text:
        raise RuntimeError(f"{name}: {text[:300] or 'empty answer'}")
    (WORK / f"{name}.out.md").write_text(text)
    return text


def squeeze(s):
    return " ".join(str(s).split())


def moments():
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = db.execute("select uuid, at, title, cwd, agent_said, he_said, first from precedents order by at, uuid").fetchall()
    numbered = list(enumerate(rows))            # R-numbers stay the same whatever the cut-off, so examples can always be traced
    rows = [(i, r) for i, r in numbered if not BEFORE or r[1] < BEFORE]
    out = []
    for i, (uuid, at, title, cwd, agent, he, first) in rows:
        out.append({"id": f"R{i + 1:04d}", "at": at[:10], "where": (title or os.path.basename(cwd or "") or "an agent")[:60], "agent": squeeze(agent)[-TAIL:], "he": he.strip()[:1500], "first": bool(first)})
    return out


def note_batches():
    full, index = [], []
    if not NOTES.is_dir():
        log(f"no notes folder at {NOTES}; reading answers only (pass --notes <folder> to add notes)")
        return []
    for f in sorted(glob.glob(str(NOTES / "*.md"))):
        s = open(f).read()
        name = os.path.basename(f)[:-3]
        kind = (re.search(r"^\s*type:\s*(\w+)", s, re.M) or [None, "none"])[1]
        desc = (re.search(r"^description:\s*(.+)$", s, re.M) or [None, ""])[1].strip().strip('"')
        body = s.split("---", 2)[-1].strip() if s.startswith("---") else s
        if name in ("MEMORY",) or name.startswith("index-"):
            continue
        about_him = kind in ("feedback", "user") or re.search(r"answers|decision|approved|rejected|standard|preference|vision|definition|design-bar|direction|rule", name)
        if about_him:
            full.append(f"### [{name}] ({kind})\n{desc}\n{body[:6000]}\n")
        else:
            index.append(f"- [{name}] {desc[:260]}")
    batches, cur = [], ""
    for block in full:
        if len(cur) + len(block) > BATCH:
            batches.append(cur)
            cur = ""
        cur += block + "\n"
    batches.append(cur + "\nOther notes (one line each, for context only):\n" + "\n".join(index))
    return batches


MAP = """Below are real moments from the user's work with his Claude Code agents. Each shows the end of what an agent had just said, then exactly what the user typed back (typos and all). The user is not a programmer. I am building a playbook so that an assistant can answer his agents the way he would, so I need evidence of how he actually decides, not a flattering summary.

From THIS batch only, write these sections:

A. PATTERNS. The recurring kinds of moments and how he responds. For each: the situation (what the agent had done or asked), what he does (approves, redirects, rejects, asks for something, tells the agent to decide), what changes his answer, about how many moments in this batch show it, and 2 to 4 examples written exactly as  [R0123] "his exact words"  (copy his words character for character, at most 200 characters; you may cut only at the start or end with …).
B. HARD LINES. What he never accepts and what he always demands, with example ids.
C. WHAT HE DELEGATES AND WHAT HE KEEPS. Decisions he tells agents to make themselves, and decisions he insists on making.
D. VOICE. How he writes to agents: length, tone, recurring phrases (quote them with ids), how he shows approval, annoyance and urgency.
E. SURPRISES. Answers a generic assistant would not have predicted, with ids.

Rules: evidence only. Every claim cites at least one R-id from this batch. Do not smooth over contradictions; say what they depend on. Opening instructions (marked OPENING) show what he asks for at the start of a job; use them for B, C and D. At most 1,900 words. Plain text with the five headings.

THE MOMENTS
"""

MAP_NOTES = """Below are notes that the user's assistant has kept about his standing rules, corrections and design answers (each note has a name in brackets, a one-line description and a body; many quote him). The user is not a programmer. I am building a playbook so that an assistant can answer his Claude Code agents the way he would.

From these notes only, write these sections:

A. PATTERNS. Kinds of moments an agent brings to him and how he responds, with the note names in [brackets] and his quoted words where a note quotes him.
B. HARD LINES. What he never accepts and what he always demands.
C. WHAT HE DELEGATES AND WHAT HE KEEPS.
D. VOICE. How he wants to be written to and how he writes.
E. SURPRISES. Rules a generic assistant would get wrong.

Rules: only what the notes say. Cite the note name for every claim. Prefer rules that decide how an agent's question should be answered on his behalf over facts about tools. At most 1,900 words. Plain text with the five headings.

THE NOTES
"""

REDUCE = """You are writing the PLAYBOOK that an assistant (the "manager") reads every time one of the user's Claude Code agents stops and needs an answer. The manager uses it to suggest the answer the user would give and to word it the way he writes. The user is not a programmer. His test for this playbook: he should look at a suggested answer and think "that is exactly how I would have responded".

Below are evidence extracts. Extracts 1 to {n} each came from a separate batch of his real answers to agents (examples are tagged [R0123] with his exact words). The last {m} came from notes kept on his standing rules (tagged with [note-names]).

Write the playbook with exactly these parts:

1. HOW HE ANSWERS, BY KIND OF MOMENT. 14 to 22 kinds of moment, the ones an agent most often stops on (for example: it finished and asks whether to carry on; it offers options; it shows a page or mockup; it reports a failure; it asks to commit or push; it asks a scope question; it gives a long report; it stalls or loops; it claims something is fixed). For each, in this shape:
   WHEN: the moment, in one line.
   HE USUALLY: what he answers, concretely.
   UNLESS: what changes it.
   IN HIS WORDS: 1 to 3 examples, each on its own line, written exactly as  [E1 · R0123] “his exact words”  (number the E's from 1 upward across the whole playbook; the words must be copied exactly from an extract, with the R-id it had there).
2. HARD LINES. What he never accepts and always demands. Short list; cite [E… · R…] examples or [note-names].
3. WHAT HE LETS AGENTS DECIDE, AND WHAT HE KEEPS.
4. HIS VOICE TO AGENTS. How to word an answer for him: length, directness, phrases he uses, what he never says. The manager should match his directness and vocabulary, never his typos.
5. WHAT A GENERIC ASSISTANT GETS WRONG ABOUT HIM.

Rules:
- Only what the extracts support. Where batches disagree, give the condition it depends on instead of an average.
- An example may be used only if its exact words and R-id appear in an extract. Never write an example from memory or reword one.
- Weigh patterns seen in several batches above one-offs, and recent months above older ones when they conflict.
- {always}
- Plain text, no tables. At most 2,700 words. Begin with the line: PLAYBOOK: how the user answers his agents (built {today} from {count} of his own answers and {notes} notes).

THE EXTRACTS
"""


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    ms = moments()
    json.dump(ms, open(WORK / (f"{TAG}-moments.json" if TAG else "moments.json"), "w"))
    blocks = [f"[{m['id']}] {m['at']} · {m['where']}" + (" · OPENING\n" if m["first"] else "\n") + ("" if m["first"] else f"AGENT (end of its message): …{m['agent']}\n") + f"USER: {m['he']}\n" for m in ms]
    batches, cur = [], ""
    for b in blocks:
        if len(cur) + len(b) > BATCH:
            batches.append(cur)
            cur = ""
        cur += b + "\n"
    batches.append(cur)
    notes = note_batches()
    log(f"start: {len(ms)} moments in {len(batches)} batches ({sum(map(len, batches)):,} characters), notes in {len(notes)} batches ({sum(map(len, notes)):,} characters), model {MODEL}, budget ${BUDGET:.0f}")
    jobs = [(f"moments-{i + 1}", MAP + b) for i, b in enumerate(batches)] + [(f"notes-{i + 1}", MAP_NOTES + b) for i, b in enumerate(notes)]
    extracts = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(ask, name, prompt): name for name, prompt in jobs}
        for f in concurrent.futures.as_completed(futures):
            name = futures[f]
            try:
                extracts[name] = f.result()
            except Exception as e:
                log(f"{name}: FAILED {e!r}")
    missing = [name for name, _ in jobs if name not in extracts]
    if missing:
        log(f"retrying {missing}")
        for name, prompt in jobs:
            if name in missing:
                try:
                    extracts[name] = ask(name + "-retry", prompt)
                except Exception as e:
                    log(f"{name}: FAILED AGAIN {e!r}")
    got = [name for name, _ in jobs if name in extracts]
    if len(got) < len(jobs) - 1:
        raise SystemExit(f"too many batches failed ({len(jobs) - len(got)} of {len(jobs)}); nothing written")
    body = "\n\n".join(f"===== EXTRACT {i + 1} ({name}) =====\n{extracts[name]}" for i, name in enumerate(got))
    n_m = sum(name.startswith("moments") for name in got)
    play = ask("playbook", REDUCE.format(n=n_m, m=len(got) - n_m, always=ALWAYS, today=time.strftime("%Y-%m-%d"), count=len(ms), notes=len(glob.glob(str(NOTES / "*.md")))) + body, minutes=25)

    # every example must be his words, exactly: check each against what he really typed, and drop the ones that are not
    by_id = {m["id"]: m for m in ms}
    norm = lambda s: re.sub(r"[\s]+", " ", s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')).strip().lower()
    examples, kept, dropped = {}, 0, 0

    def check(match):
        nonlocal kept, dropped
        e, r, quote = match.group(1), match.group(2), match.group(3)
        core = norm(quote.strip("… .")).strip('"')
        m = by_id.get(r)
        if not (m and core and core in norm(m["he"])):
            m = next((x for x in ms if core and len(core) > 12 and core in norm(x["he"])), None)      # right words, wrong id
        if not m:
            dropped += 1
            return ""
        kept += 1
        when = time.strftime("%b %-d", time.strptime(m["at"], "%Y-%m-%d"))
        examples[e] = {"when": when, "where": m["where"], "quote": quote.strip()[:240], "r": m["id"]}
        return f"[{e} · {when} · {m['where']}] “{quote.strip()}”"

    checked = re.sub(r"\[(E\d+)\s*·\s*(R\d{4})\]\s*[“\"](.+?)[”\"](?=\s*$|\s*\n)", check, play, flags=re.M)
    checked = re.sub(r"\n[ \t]*\n[ \t]*\n+", "\n\n", checked)
    out_p, out_e = HERE / (f"playbook-{TAG}.md" if TAG else "playbook.md"), HERE / (f"examples-{TAG}.json" if TAG else "examples.json")
    out_p.write_text(checked.strip() + "\n")
    json.dump(examples, open(out_e, "w"), indent=1)
    os.chmod(out_p, 0o600)
    os.chmod(out_e, 0o600)
    log(f"done: playbook {len(checked):,} characters, {kept} examples verified as his exact words, {dropped} removed as not exact · total cost ${spent[0]:.2f}")


if __name__ == "__main__":
    main()
