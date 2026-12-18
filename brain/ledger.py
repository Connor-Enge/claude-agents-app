#!/usr/bin/env python3
"""Step 2 for the manager: a record of what the user decided (kept apart from what others asked), cards for each
project, who is who, and how he writes to people. Built from the notes the full-history census wrote
(dark-factory/job-map/census), so nothing in Slack, Zoom, Jira or GitHub is read a second time.

  ledger.py [--budget 150] [--workers 8] [--only-map]

Each piece of the census notes is read once (its result is cached by content, so a later run only reads what is new).
Output beside this script: decisions.db, projects/<name>.md, projects/index.json, people.md, voice.md, ledger.log."""

import concurrent.futures, glob, hashlib, json, os, re, sqlite3, subprocess, sys, threading, time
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
WORK = HERE / "work" / "ledger"
CENSUS = Path(workshop()) / "dark-factory/job-map/census"
CLAUDE = claude_bin()
arg = lambda name, default: sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
BUDGET, WORKERS = float(arg("--budget", "150")), int(arg("--workers", "8"))
PIECE = 110_000
spent, lock = [0.0], threading.Lock()


def log(text):
    with lock:
        with open(HERE / "ledger.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    print(text, flush=True)


def ask(name, prompt, model="opus", effort="medium", minutes=25):
    with lock:
        if spent[0] > BUDGET:
            raise RuntimeError(f"over the ${BUDGET:.0f} budget")
    p = subprocess.run([CLAUDE, "-p", "--model", model, "--effort", effort, "--output-format", "json", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--tools", "", "--disable-slash-commands", "--no-session-persistence",
                        "--system-prompt", "You are a careful records clerk. You work only from the text you are given, you attribute every statement to the person the text attributes it to, and you never invent a quote, a date or a number."],
                       input=prompt, capture_output=True, text=True, timeout=minutes * 60, cwd=str(WORK),
                       env=dict(os.environ, DISABLE_PROMPT_CACHING="1", PATH=f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"))
    try:
        d = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"{name}: no answer ({(p.stderr or p.stdout)[:200]})")
    cost = float(d.get("total_cost_usd") or 0)
    with lock:
        spent[0] += cost
        total = spent[0]
    log(f"{name}: ${cost:.2f} · total ${total:.2f}")
    text = (d.get("result") or "").strip()
    if d.get("is_error") or not text:
        raise RuntimeError(f"{name}: {text[:200] or 'empty answer'}")
    return text


def pieces():
    files = sorted(set(glob.glob(str(CENSUS / "*/*.notes.md")) + glob.glob(str(CENSUS / "*/parts/*.notes.md")) + glob.glob(str(CENSUS / "*/*.summary.md"))))
    files = [f for f in files if not any(part.startswith("_") for part in os.path.relpath(f, CENSUS).split(os.sep))]      # _pre-june and the like are parked, not used
    out = []
    for f in files:
        name = os.path.relpath(f, CENSUS)
        try:
            text = open(f, errors="replace").read()
        except OSError:
            continue
        blocks, cur = re.split(r"(?m)^(?=## )", text), ""
        for b in blocks:
            while len(b) > PIECE:                       # one very long entry: cut it at a line break
                cut = b.rfind("\n", 0, PIECE)
                cut = cut if cut > PIECE // 2 else PIECE
                if cur:
                    out.append((name, cur))
                    cur = ""
                out.append((name, b[:cut]))
                b = b[cut:]
            if len(cur) + len(b) > PIECE:
                out.append((name, cur))
                cur = ""
            cur += b
        if cur.strip():
            out.append((name, cur))
    return out


MAP = """Below is one piece of the notes from a full-history census of the user's work. The notes were written by readers who went through Slack, meetings, Jira, GitHub and his local files; they say who said or did what, and they quote the user in places. Source of this piece: {name}.

Leave out, completely, anything dated before 2026-06-01, and anything undated that is not clearly from June 2026 or later. Everything since June is in, including other people's messages and whole channels.

Pull the record out of it as ONE JSON object and nothing else:

{{"decisions": [{{"date": "YYYY-MM-DD, or YYYY-MM if the day is not given, or empty",
                 "area": "the project, page family or topic, in 2 to 5 words, as the notes call it",
                 "who": "The user, or the other person's name",
                 "kind": "decided | committed | rule | rejected | asked | suggested | approved",
                 "what": "one plain sentence a stranger would understand",
                 "quote": "his or her exact words if the notes give them in quotation marks, otherwise empty",
                 "source": "the id or link the notes give for it, otherwise empty"}}],
 "people": [{{"name": "", "role": "what the notes say they do", "with_user": "what they and the user work on together, how they deal with each other"}}],
 "projects": [{{"name": "as the notes call it", "what": "what it is, in one or two sentences", "state": "where it stands and the dated milestones the notes give", "numbers": "the figures the notes give, with dates", "open": "what is unresolved"}}],
 "voice": [{{"audience": "teammate | leadership | vendor | channel | agent", "quote": "The user's exact words from the notes, in quotation marks there", "source": ""}}]}}

Rules:
- "who" is the person the notes attribute it to. Something another person asked for or suggested is theirs (kind asked or suggested), never the user's decision, even if he was in the room. Machine-written posts from his account (monitor briefs) are not his words: leave them out of decisions and voice.
- Include every decision, commitment, standing rule, rejection and approval in this piece, the user's and other people's. Up to 90 entries; if there are more, keep the user's own first.
- Up to 25 people, 15 projects and 30 voice quotes. Voice quotes must be copied exactly from inside quotation marks in the notes.
- Leave out HR, health, pay, hiring-candidate and purely personal content.
- No commentary, no markdown fences: the JSON object only.

THE NOTES
{text}"""


def read_piece(i, name, text):
    key = hashlib.sha1((name + "\n" + text).encode()).hexdigest()[:16]
    cache = WORK / f"{key}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    for attempt in (1, 2):
        try:
            raw = ask(f"piece {i} ({name}){' again' if attempt == 2 else ''}", MAP.format(name=name, text=text))
            got = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            got["_source"] = name
            cache.write_text(json.dumps(got))
            return got
        except (ValueError, RuntimeError, subprocess.SubprocessError) as e:
            log(f"piece {i} ({name}): {e!r}")
            if "budget" in str(e):
                break
    return None


AREAS = """Below are the names that census readers used for projects, page families and topics in the user's work, each with how many recorded decisions carry it. Many are the same thing under different names.

Group them into at most 45 real projects or topics. Return ONE JSON object and nothing else:
{{"projects": [{{"slug": "lowercase-with-hyphens", "title": "the plain name the user would use", "aliases": ["every name from the list that belongs to it, copied exactly"], "keywords": ["6 to 14 words or short phrases (page paths, ticket prefixes, product names, people) that would appear in an agent's message about this project"]}}]}}
Every name with 3 or more decisions must appear in exactly one project's aliases. Put true leftovers in a project with slug "other".

THE NAMES
{names}"""

CARD = """Write the project card that the user's assistant reads before it answers one of his AI agents working on this project. The user is not a programmer. The card must let the assistant answer the way he would, so it has to know what he has already decided and what is merely someone else's wish.

Project: {title}

Use only the record below (each line: date | who | kind | what | "quote" | source; then project facts). Write plain text with exactly these headings, at most 520 words in all:

WHAT IT IS (2 sentences)
WHERE IT STANDS (dated, newest first)
WHAT THE USER HAS DECIDED (dated, newest first; his own decisions, commitments, rules and rejections only; give his exact words in quotation marks where the record has them)
WHAT OTHERS HAVE ASKED OR SUGGESTED (name them; these are not his decisions unless the record shows he agreed)
WHO IS INVOLVED
NUMBERS THAT MATTER (with dates)
STILL OPEN

Where records conflict, the later one wins and say so. Never add anything the record does not contain.

THE RECORD
{record}"""

PEOPLE = """From the entries below (name | role | how they work with the user), write "who is who" for his assistant: one or two lines per person, most involved first, merging duplicate entries for the same person. Say what each does, what they and the user work on, and whose word carries the most weight where the entries say so. At most 1,000 words, plain text, no headings other than the first line "WHO IS WHO". Only what the entries say.

{record}"""

VOICE = """Below are things the user actually wrote to people, grouped by audience, copied from the record. Write a guide to how he writes to people, for an assistant that drafts messages for him to send himself. For each audience (teammates, leadership, vendors, channels): how long, how direct, how he opens and closes, what he never does, and 6 to 10 of his real lines as examples, copied exactly. Then a short section on what all of them share. At most 900 words, plain text. Use only these quotes; never invent one.

{record}"""


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    (HERE / "projects").mkdir(exist_ok=True)
    ps = pieces()
    log(f"start: {len(ps)} pieces of census notes ({sum(len(t) for _, t in ps):,} characters), budget ${BUDGET:.0f}, {WORKERS} at a time")
    got = [None] * len(ps)
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(read_piece, i, name, text): i for i, (name, text) in enumerate(ps)}
        for f in concurrent.futures.as_completed(futures):
            got[futures[f]] = f.result()
    done = [g for g in got if g]
    log(f"read {len(done)} of {len(ps)} pieces")

    db_path = HERE / "decisions.db"
    if db_path.exists():
        db_path.unlink()
    db = sqlite3.connect(db_path)
    db.executescript("""create table decisions(id integer primary key, date text, area text, who text, kind text, what text, quote text, source text, piece text, mine integer);
                        create virtual table dsearch using fts5(what, quote, area, id unindexed, tokenize='porter unicode61');""")
    people, projects, voice, seen = [], [], [], set()
    for g in done:
        for d in g.get("decisions") or []:
            if not isinstance(d, dict) or not str(d.get("what") or "").strip():
                continue
            if re.match(r"\d{4}-\d{2}", str(d.get("date") or "")) and str(d["date"])[:7] < "2026-06":      # his rule: nothing before June 2026
                continue
            key = (str(d.get("date"))[:10], str(d.get("what"))[:80].lower())
            if key in seen:
                continue
            seen.add(key)
            who = str(d.get("who") or "").strip()
            mine = int(who.lower().startswith(("The user", "user", "me")) and str(d.get("kind") or "") not in ("asked", "suggested"))
            cur = db.execute("insert into decisions(date, area, who, kind, what, quote, source, piece, mine) values (?,?,?,?,?,?,?,?,?)",
                             (str(d.get("date") or "")[:10], str(d.get("area") or "")[:80], who[:60], str(d.get("kind") or "")[:20], str(d["what"])[:500], str(d.get("quote") or "")[:500], str(d.get("source") or "")[:300], g["_source"], mine))
            db.execute("insert into dsearch(what, quote, area, id) values (?,?,?,?)", (str(d["what"])[:500], str(d.get("quote") or "")[:500], str(d.get("area") or "")[:80], cur.lastrowid))
        people += [p for p in g.get("people") or [] if isinstance(p, dict) and p.get("name")]
        projects += [dict(p, _source=g["_source"]) for p in g.get("projects") or [] if isinstance(p, dict) and p.get("name")]
        voice += [v for v in g.get("voice") or [] if isinstance(v, dict) and v.get("quote")]
    db.commit()
    n, mine = db.execute("select count(*), sum(mine) from decisions").fetchone()
    log(f"record: {n} entries ({mine} are the user's own decisions, commitments, rules or rejections), {len(people)} people entries, {len(projects)} project entries, {len(voice)} quotes")
    os.chmod(db_path, 0o600)
    json.dump({"people": people, "projects": projects, "voice": voice}, open(WORK / "raw.json", "w"))
    if "--only-map" in sys.argv:
        return

    # one name per project
    counts = {}
    for (area,) in db.execute("select area from decisions"):
        counts[area] = counts.get(area, 0) + 1
    for p in projects:
        counts[str(p["name"])[:80]] = counts.get(str(p["name"])[:80], 0) + 2
    names = "\n".join(f"{c}  {a}" for a, c in sorted(counts.items(), key=lambda x: -x[1]) if a and c >= 2)[:120_000]
    gkey = WORK / ("groups-" + hashlib.sha1(names.encode()).hexdigest()[:12] + ".json")       # paid for once per set of names
    if gkey.exists():
        groups = json.loads(gkey.read_text())
    else:
        raw = ask("project names", AREAS.format(names=names), model="fable", effort="medium")
        groups = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])["projects"]
        gkey.write_text(json.dumps(groups))
    all_rows = db.execute("select date, who, kind, what, quote, source, area from decisions order by date desc").fetchall()      # read here: the cards are written on other threads
    alias = {a.lower(): g["slug"] for g in groups for a in g.get("aliases") or []}
    index = {}

    def card(g):
        slug = re.sub(r"[^a-z0-9-]", "", str(g.get("slug") or ""))[:50]
        mine_names = {a.lower() for a in g.get("aliases") or []}
        rows = [r for r in all_rows if r[6].lower() in mine_names]
        facts = [p for p in projects if str(p["name"])[:80].lower() in mine_names]
        if slug in ("", "other") or len(rows) + len(facts) < 6:
            return None
        record = "\n".join(f"{d} | {w} | {k} | {what} | \"{q}\" | {s}" for d, w, k, what, q, s, _ in rows)[:150_000]
        record += "\n\nPROJECT FACTS\n" + "\n".join(f"- {p.get('what', '')} STATE: {p.get('state', '')} NUMBERS: {p.get('numbers', '')} OPEN: {p.get('open', '')}" for p in facts)[:40_000]
        out = HERE / "projects" / f"{slug}.md"
        ckey = WORK / ("card-" + hashlib.sha1((slug + record).encode()).hexdigest()[:12] + ".md")
        if ckey.exists():
            text = ckey.read_text()
        else:
            text = ask(f"card {slug}", CARD.format(title=g.get("title") or slug, record=record), model="fable", effort="medium")
            ckey.write_text(text)
        out.write_text(text + "\n")
        return slug, {"title": g.get("title") or slug, "aliases": sorted(mine_names), "keywords": [str(k).lower() for k in g.get("keywords") or []], "entries": len(rows)}

    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for res in pool.map(lambda g: (lambda: card(g))() if True else None, groups):
            if res:
                index[res[0]] = res[1]
    json.dump(index, open(HERE / "projects" / "index.json", "w"), indent=1)
    log(f"project cards: {len(index)}")

    ppl = "\n".join(f"{p.get('name')} | {p.get('role', '')} | {p.get('with_user', '')}" for p in people)[:260_000]
    (HERE / "people.md").write_text(ask("who is who", PEOPLE.format(record=ppl), model="fable", effort="medium") + "\n")
    by = {}
    for v in voice:
        by.setdefault(str(v.get("audience") or "other").lower(), []).append(str(v["quote"])[:400])
    vo = "\n\n".join(f"TO {a.upper()}:\n" + "\n".join("- " + q for q in dict.fromkeys(qs)) for a, qs in by.items())[:260_000]
    (HERE / "voice.md").write_text(ask("voice", VOICE.format(record=vo), model="fable", effort="medium") + "\n")
    for f in list((HERE / "projects").glob("*.md")) + [HERE / "people.md", HERE / "voice.md"]:
        os.chmod(f, 0o600)
    log(f"done · total cost ${spent[0]:.2f}")


if __name__ == "__main__":
    main()
