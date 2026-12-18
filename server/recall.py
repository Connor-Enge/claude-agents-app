"""recall.py: answer "where did we land on…" from the user's record, with sources. No model here.

The app looks the question up itself (the decisions database, the project cards and the who-is-who list),
numbers what it found R1, R2, … and hands only those rows to the model, which must cite them. Afterwards
the app keeps the rows the reply cited, renumbers them 1, 2, … and shows them under the reply.

June 2026 forward only: a question about anything earlier is refused here, before any model runs, and
rows dated before 2026-06 are never handed over.
"""
import json
import os
import re
import sqlite3
import time
from pathlib import Path

SINCE = "2026-06"            # the record starts on 1 June 2026
SLACK = "https://slack.com/archives/{ch}/p{ts}"

ASKS = re.compile(r"\b(where did (we|i|it|they) land|where (are|is|do|does|did) (we|i|it|things|that|this)\b.*\b(stand|land|end up)|what did (i|we) (decide|say|agree|pick|choose|settle)|"
                  r"(did|have) (i|we) (decide|agree|say)|decided|decision|what was decided|who is\b|who's\b|who was\b|what has .{1,40} asked|asked me|asked for|"
                  r"status of|remind me|last time|when did|why did|what happened (with|to)|history of|what do we know about|on record|in the record)", re.I)
DATA = re.compile(r"\b(spik\w*|jump\w*|drop\w*|dip\w*|fall\w*|fell|falling|rose|ris(e|es|ing)|climb\w*|declin\w*|grow\w*|grew|traffic|clicks?|impressions?|ctr|rank\w*|position|visits?|sessions?|leads?|chart|graph|line|trend\w*|numbers?|up|down|higher|lower|better|worse)\b", re.I)
PLAIN_RECORD = re.compile(r"\b(decid\w*|decision|agree\w*|who is|who's|who was|on record|in the record|asked (me|for))\b", re.I)
MONTHS = "january|february|march|april|may|jan|feb|mar|apr"
BEFORE = re.compile(r"\b((in|during|since|from|back in|of|early|late|mid)[ -](" + MONTHS + r")\b(?! i\b)|(" + MONTHS + r")\.? (20(2[0-6])|\d{1,2}(st|nd|rd|th)?\b)|"
                    r"\b20(1\d|2[0-5])\b|before (june|jun)\b|last year|(in|during) the spring|before i (started|joined)|before you (started|joined))", re.I)
STOP = set("""a an and are as at be been but by can did do does for from had has have he her his how i if in into is it its just me my of on or our
our out over so than that the their them then there these they this to up was we were what when where which who whom why will with would you your
land landed decide decided decision decisions say said tell remind know asked ask asks about again anything something status thing things
stand standing happened record any all last time since june 2026 ever""".split())
KEEP = 14                    # rows handed to the model at most


def asks_data(text):
    """Is this a question about numbers: traffic, clicks, a chart, a rise or a fall? The record cannot answer that; the data can."""
    return bool(DATA.search(text or ""))


def asks_record(text):
    """Does this message ask about the past (a decision, where something stands, who someone is)?
    A question about numbers goes to the manager, which looks at the data, unless it plainly asks about a decision."""
    t = (text or "").strip()
    if not t or len(t) >= 600 or not ASKS.search(t):
        return False
    return not asks_data(t) or bool(PLAIN_RECORD.search(t))


def out_of_scope(text):
    """The refusal to show when the question is about anything before June 2026, or ''."""
    m = BEFORE.search(text or "")
    if not m:
        return ""
    return ("That is before June 2026, and the record I answer from starts on 1 June 2026. "
            "Anything earlier is out of scope, so I have not looked. Ask me about June 2026 or later and I will answer with sources.")


def words(text):
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9'/-]{1,}", text or ""):
        w = w.lower().strip("'/-")
        if len(w) > 2 and w not in STOP and w not in out:
            out.append(w)
    return out


def nice(date):
    """'2026-11-24' -> 'Nov 24, 2026'; '2026-11' -> 'Nov 2026'; '' -> 'no date on record'."""
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", date or ""):
            return time.strftime("%b %-d, %Y", time.strptime(date, "%Y-%m-%d"))
        if re.fullmatch(r"\d{4}-\d\d", date or ""):
            return time.strftime("%b %Y", time.strptime(date, "%Y-%m"))
    except ValueError:
        pass
    return "no date on record"


def where_from(source, workshop):
    """(a link to open, or a local file, or neither) for a record row's source."""
    s = (source or "").strip()
    if s.startswith(("http://", "https://")):
        return s.split()[0].rstrip(".,;)"), ""
    m = re.fullmatch(r"([CDG][A-Z0-9]{6,}):(\d{9,11})\.(\d{3,6})", s.split()[0] if s else "")
    if m:
        return SLACK.format(ch=m.group(1), ts=m.group(2) + m.group(3).ljust(6, "0")), ""
    first = re.split(r"[,;]| \(", s)[0].strip()
    if first and workshop:
        for base in (Path(workshop), Path(workshop) / ".claude"):
            p = (base / first)
            try:
                if p.is_file() and str(p.resolve()).startswith(str(Path(workshop).resolve())):
                    return "", str(p)
            except OSError:
                pass
    return "", ""


def people(question, people_file):
    """The who-is-who lines for anyone named in the question: [(name, line)]."""
    try:
        lines = [l.strip() for l in Path(people_file).read_text().splitlines() if ":" in l and not l.startswith("WHO IS WHO")]
    except OSError:
        return []
    low, hit = (question or "").lower(), []
    for l in lines:
        name = l.split(":", 1)[0].strip()
        bits = [b for b in re.split(r"[\s()]+", name) if len(b) > 2 and b[0].isupper() and b.lower() not in STOP]
        if name and any(re.search(r"\b" + re.escape(b.lower()) + r"\b", low) for b in bits[:2]):
            hit.append((name, l))
    return hit[:3]


def cards(question, projects_dir, n=2):
    """The project cards the question is about: [(slug, title, path, score)]."""
    try:
        index = json.loads((Path(projects_dir) / "index.json").read_text())
    except (OSError, ValueError):
        return []
    stem = lambda t: " ".join(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[a-z0-9/]+", t.lower()))
    q = " " + stem(question or "") + " "
    scored = []
    for slug, info in index.items():
        terms = {str(w).lower().strip() for w in (info.get("keywords") or []) + (info.get("aliases") or []) + [info.get("title") or "", slug.replace("-", " ")] if len(str(w).strip()) > 3}
        score = 0.0
        for t in terms:
            t2 = stem(t)
            if t2 and (" " + t2 + " ") in q:
                score += 1 + t2.count(" ")          # a longer name that matches says more
        if score >= 1:
            scored.append((score, slug, info.get("title") or slug))
    scored.sort(reverse=True)
    out = []
    for score, slug, title in scored[:n]:
        p = Path(projects_dir) / f"{slug}.md"
        if p.is_file() and (not out or score >= scored[0][0] * 0.6):
            out.append((slug, title, str(p), score))
    return out


def card_lines(path):
    """The dated bullets of one project card: [{"section", "date", "text", "who"}]."""
    out, section = [], ""
    try:
        text = Path(path).read_text()
    except OSError:
        return out
    for line in text.splitlines():
        if re.fullmatch(r"[A-Z][A-Z ,'&/-]{3,}", line.strip()):
            section = line.strip()
            continue
        m = re.match(r"\s*-\s+(?:(\d{4}-\d\d(?:-\d\d)?(?:/\d\d)?)\s*:\s*)?(.*)", line)
        if not m or not m.group(2).strip():
            continue
        date, body = (m.group(1) or "")[:10], m.group(2).strip()
        who = "The user" if "THE USER HAS DECIDED" in section else ""
        if "OTHERS" in section:
            w = re.match(r"([A-Z][\w.'-]+(?: [A-Z][\w.'-]+)?):\s*(.*)", body)
            who, body = (w.group(1), w.group(2)) if w else ("someone else", body)
        out.append({"section": section, "date": date, "text": body, "who": who})
    return out


def lookup(question, decisions_db, projects_dir, people_file, workshop=""):
    """What the record holds for this question: {"rows": [...], "cards": [...], "people": [...]}. Each row has a ref (R1…)."""
    ws = words(question)
    rows = []
    named = people(question, people_file)
    for name, line in named:
        rows.append({"kind": "person", "date": "", "who": name, "area": "who is who", "text": line.split(":", 1)[1].strip(), "quote": "", "mine": 0,
                     "link": "", "file": str(people_file), "source": "people.md"})
    found = cards(question, projects_dir)
    for slug, title, path, _ in found:
        bullets = card_lines(path)
        def fit(b):
            t = b["text"].lower()
            return sum(1 for w in ws if w in t) + (0.5 if b["who"] == "The user" else 0) + (0.3 if b["date"] >= "2026-11" else 0)
        stand = [b for b in bullets if "WHERE IT STANDS" in b["section"]][:3]
        best = sorted((b for b in bullets if b not in stand and ("DECIDED" in b["section"] or "OTHERS" in b["section"])), key=fit, reverse=True)[:6]
        for b in stand + best:
            if b["date"] and b["date"] < SINCE:
                continue
            rows.append({"kind": "card", "date": b["date"], "who": b["who"] or "the record", "area": title, "text": b["text"][:500], "quote": "",
                         "mine": 1 if b["who"] == "The user" else 0, "link": "", "file": path, "source": f"project card: {title}",
                         "section": b["section"].capitalize()})
    terms = ws[:24]
    person = []
    if terms and Path(decisions_db).exists():
        try:
            db = sqlite3.connect(f"file:{decisions_db}?mode=ro", uri=True, timeout=3)
            q = " OR ".join('"' + w.replace('"', "") + '"' for w in terms)
            got = db.execute("""select d.id, d.date, d.area, d.who, d.kind, d.what, d.quote, d.source, d.mine, bm25(dsearch) from dsearch join decisions d on d.id = dsearch.id
                                where dsearch match ? and (d.date >= ? or d.date = '' or d.date is null) order by bm25(dsearch) limit 160""", (q, SINCE)).fetchall()
            person = []
            for nm, _ in named:                 # a person question: everything they asked or suggested, newest first, and his decisions that name them
                first = nm.split()[0]
                person += db.execute("""select id, date, area, who, kind, what, quote, source, mine from decisions where who like ? and mine = 0 and kind in ('asked', 'suggested', 'committed')
                                        and (date >= ? or date = '' or date is null) order by date desc limit 10""", (f"%{first}%", SINCE)).fetchall()
                person += db.execute("""select id, date, area, who, kind, what, quote, source, mine from decisions where mine = 1 and what like ? and (date >= ? or date = '' or date is null)
                                        order by date desc limit 4""", (f"%{first}%", SINCE)).fetchall()
            db.close()
        except sqlite3.Error:
            got = []
        aliases = {a for _, title, _, _ in found for a in [title.lower()]}
        seen, scored = set(), []
        for did, date, area, who, kind, what, quote, source, mine, rank in got:
            key = (what or "")[:120]
            if did in seen or key in seen:
                continue
            seen.update([did, key])
            hits = sum(1 for w in terms if w in ((what or "") + " " + (area or "") + " " + (quote or "")).lower())
            score = -rank * (1 + 0.35 * hits) * (1.5 if mine else 1.0) * (1.25 if (area or "").lower() in aliases else 1.0) * (1.1 if (date or "") >= "2026-10" else 1.0) * (0.7 if not date else 1.0)
            scored.append((score, did, date or "", area or "", who or "", kind or "", what or "", quote or "", source or "", int(mine or 0)))
        scored.sort(reverse=True)
        picked = []
        if named:                               # about a person: their own rows first, deduplicated, then a few of the best word matches
            for did, date, area, who, kind, what, quote, source, mine in person:
                key = (what or "")[:60]
                if did not in [p[1] for p in picked] and key not in [(p[6] or "")[:60] for p in picked]:
                    picked.append((0, did, date or "", area or "", who or "", kind or "", what or "", quote or "", source or "", int(mine or 0)))
            picked += [x for x in scored if x[1] not in [p[1] for p in picked]][:max(0, KEEP - len(picked))]
        else:
            picked = sorted([x for x in scored if x[9]][:8] + [x for x in scored if not x[9]][:5], key=lambda x: -x[0])
        for _, did, date, area, who, kind, what, quote, source, mine in picked:
            link, f = where_from(source, workshop)
            rows.append({"kind": "decision", "id": did, "date": date, "who": who or ("The user" if mine else "someone"), "area": area, "text": what.strip()[:500],
                         "quote": quote.strip()[:300], "mine": mine, "what_kind": kind, "link": link, "file": f, "source": source[:200]})
    rows = rows[:KEEP + len(named)]
    for i, r in enumerate(rows):
        r["ref"] = f"R{i + 1}"
    return {"rows": rows, "cards": [{"title": t, "file": p} for _, t, p, _ in found], "people": [n for n, _ in named]}


def for_prompt(found):
    """The rows as the model sees them, one per line, each saying plainly whose it is."""
    out = []
    for r in found["rows"]:
        if r["kind"] == "person":
            whose = f"who is who: {r['who']}"
        elif r["kind"] == "card" and "STANDS" in (r.get("section") or "").upper():
            whose = "where it stands, per his project card"
        elif r["mine"]:
            whose = "HIS OWN decision" if r.get("what_kind") not in ("asked",) else "his own ask"
        else:
            whose = f"NOT his decision: {r.get('what_kind') or 'noted'} by {r['who']}"
        line = f"[{r['ref']}] {nice(r['date'])} · {r['area']} · {whose}: {r['text']}"
        if r.get("quote") and r["quote"] != r["text"]:
            line += f' Words on record: "{r["quote"]}"'
        out.append(line)
    return "\n".join(out)


def cite(reply, found):
    """Keep the rows the reply cites, in the order it cites them; renumber [R7] to [1]. Returns (text, sources)."""
    by = {r["ref"]: r for r in found["rows"]}
    order = []
    for group in re.findall(r"\[((?:R\d+\s*,\s*)*R\d+)\]", reply or ""):
        for ref in re.findall(r"R\d+", group):
            if ref in by and ref not in order:
                order.append(ref)
    num = {ref: i + 1 for i, ref in enumerate(order)}
    def swap(m):
        refs = [x.strip() for x in m.group(1).split(",")]
        keep = [str(num[x]) for x in refs if x in num]
        return "[" + ", ".join(keep) + "]" if keep else ""
    text = re.sub(r"\[((?:R\d+\s*,\s*)*R\d+)\]", swap, reply or "")
    text = re.sub(r"\s+\.", ".", text)
    sources = []
    for ref in order:
        r = by[ref]
        sources.append({"n": num[ref], "date": r["date"], "when": nice(r["date"]), "who": r["who"], "area": r["area"], "text": r["text"][:300],
                        "quote": r.get("quote", "")[:240], "mine": bool(r["mine"]), "kind": r["kind"], "link": r.get("link", ""),
                        "file": r.get("file", ""), "file_name": os.path.basename(r.get("file", "")) if r.get("file") else "", "source": r.get("source", "")})
    return text, sources
