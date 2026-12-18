"""Tests for the daily checks card data, the guess score and answers from the record. No network, no model, no live files.
Run: /opt/homebrew/bin/python3 server/tests/test_w5.py"""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import recall    # noqa: E402
import scoring   # noqa: E402

fails = 0


def check(name, ok, got=None):
    global fails
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  (got {got!r})"))
    fails += 0 if ok else 1


# ---- the guess score
check("same words, other spacing, count as written", scoring.compare("Yes, push it.", "Yes,  push it.\n")[0] == "as written")
k, ch = scoring.compare("just me for now", "just me for now, and copy Sam on it")
check("most of the guess kept is edited", k == "edited" and 0 < ch < 0.5, (k, ch))
check("something else is different", scoring.compare("Monday", "Thursday mornings, before the 10am standup")[0] == "different")
check("no guess, no score", scoring.compare("", "anything")[0] == "")
now = time.mktime((2026, 12, 2, 12, 0, 0, 0, 0, -1))            # a Wednesday
recs = [{"at": now - 3600, "stop_kind": "scope", "guess_kind": "as written"},
        {"at": now - 2 * 86400 - 3600, "stop_kind": "scope", "guess_kind": "edited"},       # Monday this week
        {"at": now - 4 * 86400, "stop_kind": "carry on", "guess_kind": "different"},        # Saturday last week
        {"at": now - 30 * 86400, "stop_kind": "carry on", "guess_kind": "as written"},
        {"at": now, "stop_kind": "scope", "kind": "as drafted"}]                             # no guess: not counted
t = scoring.tally(recs, now)
check("this week counts Monday on", t["this"]["n"] == 2 and t["this"]["as written"] == 1 and t["this"]["edited"] == 1, t["this"])
check("last week is the week before", t["last"]["n"] == 1 and t["last"]["different"] == 1, t["last"])
check("all counts every guess", t["all"]["n"] == 4 and t["all"]["kinds"]["carry on"]["n"] == 2, t["all"])
many = [{"at": now, "stop_kind": "carry on", "guess_kind": "as written"}] * 18 + [{"at": now, "stop_kind": "carry on", "guess_kind": "edited"}] * 2
check("18 of 20 written meets the bar", scoring.earned(many, "carry on", 20, 0.9)[0])
check("19 answers do not", not scoring.earned(many[:19], "carry on", 20, 0.9)[0])
check("17 of 20 does not", not scoring.earned(many[:17] + [{"at": now, "stop_kind": "carry on", "guess_kind": "different"}] * 3, "carry on", 20, 0.9)[0])

# ---- the record
check("a question about the past is recognised", recall.asks_record("Where did we land on the dealerships page?"))
check("an instruction is not", not recall.asks_record("Tell the deals agent to push the fix"))
check("before June is refused", bool(recall.out_of_scope("what did we decide in May about the homepage?")))
check("2025 is refused", bool(recall.out_of_scope("what happened with rankings in 2025?")))
check("'may' as a verb is not refused", not recall.out_of_scope("may I ask where we landed on lease pages?"))
check("November is fine", not recall.out_of_scope("what did I decide on Nov 24 about dealer pages?"))

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    db = sqlite3.connect(tmp / "decisions.db")
    db.execute("create table decisions(id integer primary key, date text, area text, who text, kind text, what text, quote text, source text, piece text, mine integer)")
    db.execute("create virtual table dsearch using fts5(what, quote, area, id unindexed, tokenize='porter unicode61')")
    rows = [(1, "2026-11-24", "lease pages", "The user", "decided", "Lease pages show the monthly price first.", "monthly first", "https://example.com/a", "", 1),
            (2, "2026-11-25", "lease pages", "Pat Doe", "asked", "Pat asked to show the lease price with taxes.", "", "C0ABCDEF12:1790000000.123456", "", 0),
            (3, "2026-05", "lease pages", "The user", "decided", "An old lease price decision from May.", "", "", "", 1)]
    db.executemany("insert into decisions values (?,?,?,?,?,?,?,?,?,?)", rows)
    db.executemany("insert into dsearch(what, quote, area, id) values (?,?,?,?)", [(r[5], r[6], r[2], r[0]) for r in rows])
    db.commit(); db.close()
    (tmp / "projects").mkdir()
    (tmp / "projects" / "index.json").write_text(json.dumps({"lease-pages": {"title": "Lease pages", "keywords": ["lease pages"], "aliases": []}}))
    (tmp / "projects" / "lease-pages.md").write_text("WHERE IT STANDS\n- 2026-11-30: Built locally.\n\nWHAT THE USER HAS DECIDED\n- 2026-11-24: Monthly price first.\n\nWHAT OTHERS HAVE ASKED OR SUGGESTED\n- Pat Doe: taxes in the price.\n")
    (tmp / "people.md").write_text("WHO IS WHO\n\nPat Doe: Lease product manager.\n")
    f = recall.lookup("what did I decide about lease pricing on the lease pages?", tmp / "decisions.db", tmp / "projects", tmp / "people.md", str(tmp))
    texts = [r["text"] for r in f["rows"]]
    check("finds his decision", any("monthly price first" in t.lower() for t in texts), texts)
    check("never hands over anything before June", not any("from May" in t for t in texts), texts)
    pat = [r for r in f["rows"] if r["who"].startswith("Pat")]
    check("someone else's ask is marked not his", pat and all(not r["mine"] for r in pat), pat)
    check("a Slack source becomes a link", any(r["link"].startswith("https://slack.com/archives/C0ABCDEF12/p1790000000123456") for r in f["rows"]), [r["link"] for r in f["rows"]])
    prompt = recall.for_prompt(f)
    check("the prompt labels others' rows", "NOT his decision" in prompt and "HIS OWN decision" in prompt, prompt)
    refs = [r["ref"] for r in f["rows"]]
    text, src = recall.cite(f"You decided monthly first [{refs[-1]}, {refs[0]}]. Pat asked about taxes [{refs[-1]}]. Made up [R99].", f)
    check("citations renumbered in order", text.startswith("You decided monthly first [1, 2].") and "[1]." in text and "R99" not in text, text)
    check("only cited rows become sources", [s["n"] for s in src] == [1, 2], src)
    p = recall.lookup("who is Pat and what has she asked me for?", tmp / "decisions.db", tmp / "projects", tmp / "people.md", str(tmp))
    check("a person question brings their line and their asks", p["people"] == ["Pat Doe"] and any(r["kind"] == "person" for r in p["rows"]) and any("taxes" in r["text"] for r in p["rows"]), p["rows"])

print("all passed" if not fails else f"{fails} failed")
sys.exit(1 if fails else 0)
