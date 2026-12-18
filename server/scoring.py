"""scoring.py: how close the manager's "What I think you'd say" came to what the user really sent. No model here.

Every answer he gives in the Manager tab to a question or report that carried a guess is filed in outcomes.jsonl
with the guess beside what he sent. Each is one of three:
  "as written"  he sent the guess exactly (spaces and line breaks aside),
  "edited"      he changed it but kept most of it (at least half the words in the same order),
  "different"   he wrote something else.
The score is counted by calendar week (Monday to Sunday, this Mac's time) and by kind of question.
"""
import difflib
import re
import time

KEPT = 0.5          # share of the guess's words kept, in order, for an answer to count as "edited" rather than "different"


def norm(text):
    return " ".join((text or "").split())


def compare(guess, sent):
    """("as written" | "edited" | "different", how much of it changed, 0 to 1)."""
    g, s = norm(guess), norm(sent)
    if not g:
        return "", 0.0
    if g == s:
        return "as written", 0.0
    gw, sw = re.findall(r"\w+|[^\w\s]", g.lower()), re.findall(r"\w+|[^\w\s]", s.lower())
    ratio = difflib.SequenceMatcher(None, gw, sw, autojunk=False).ratio()
    return ("edited" if ratio >= KEPT else "different"), round(1 - ratio, 2)


def week_start(at):
    """Monday 00:00 (local time) of the week `at` falls in."""
    t = time.localtime(at)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday - t.tm_wday, 0, 0, 0, 0, 0, -1))


def blank():
    return {"n": 0, "as written": 0, "edited": 0, "different": 0}


def tally(records, now=None):
    """{"this": {...}, "last": {...}, "all": {...}}, each {"n", "as written", "edited", "different", "kinds": {kind: same}}."""
    now = time.time() if now is None else now
    this = week_start(now)
    last = week_start(this - 3600)
    out = {"this": dict(blank(), kinds={}, since=this), "last": dict(blank(), kinds={}, since=last), "all": dict(blank(), kinds={})}
    for r in records:
        how = r.get("guess_kind")
        if how not in ("as written", "edited", "different"):
            continue
        at = float(r.get("at") or 0)
        kind = r.get("stop_kind") or "other"
        for name in ["all"] + (["this"] if at >= this else ["last"] if at >= last else []):
            box = out[name]
            box["n"] += 1
            box[how] += 1
            k = box["kinds"].setdefault(kind, blank())
            k["n"] += 1
            k[how] += 1
    return out


def earned(records, kind, n, rate):
    """Has this kind of question had at least n guesses, with at least `rate` of them sent as written?"""
    rows = [r for r in records if r.get("guess_kind") in ("as written", "edited", "different") and (r.get("stop_kind") or "other") == kind]
    return len(rows) >= n and sum(r["guess_kind"] == "as written" for r in rows) / len(rows) >= rate, len(rows), sum(r["guess_kind"] == "as written" for r in rows)
