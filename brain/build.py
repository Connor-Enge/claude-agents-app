#!/usr/bin/env python3
"""Builds the precedent library for the Agents manager: every message the user typed to a Claude Code agent,
with what the agent had just said, pulled out of the saved conversations on this Mac. No model is used.

  build.py            read conversations that changed since the last run (the first run reads all of them)
  build.py --all      read everything again
  build.py --stats    only print what is in the library

The library is a SQLite file beside this script (precedents.db), searched by the manager when an agent stops."""
import json, os, re, sqlite3, sys, time
from pathlib import Path

HOME = os.path.expanduser("~")
ROOT = Path(HOME) / ".claude/projects"
DB = Path(__file__).resolve().parent / "precedents.db"

# conversations that are not the user talking to an agent: the manager's own short runs, test agents, scratch work
MACHINE = ("You prepare a decision card", "You are the phone side of", "You are the manager of the user's other", "Call the Slack send-message tool",
           "(From the user's manager", "[Agents app]", "You are the watch", "Use the Slack tools to send ONE direct message")
WRAP = re.compile(r"<(system-reminder|ide_opened_file|ide_selection|ide_diagnostics)>.*?</\1>", re.S)
PASTE = re.compile(r"<pasted_content[^>]*>(.*?)</pasted_content>", re.S)


def clean(text):
    """What he actually typed, without the wrappers Claude Code adds around it ('' if it was not typed by him)."""
    text = WRAP.sub("", text)
    if "<local-command-stdout>" in text or "<local-command-caveat>" in text or "<command-name>" in text:
        return ""
    if text.lstrip().startswith(("<task-notification>", "Caveat: The messages below", "[Request interrupted", "This session is being continued", "[SYSTEM NOTIFICATION")):
        return ""
    text = PASTE.sub(lambda p: "\n[pasted]\n" + p.group(1).strip()[:1200] + ("…" if len(p.group(1)) > 1200 else "") + "\n", text)
    return text.strip()


def read(path):
    """The typed messages in one conversation file, each with the agent's words just before it."""
    out, said, title, n_typed, machine = [], [], "", 0, False
    try:
        f = open(path, errors="replace")
    except OSError:
        return [], ""
    with f:
        for line in f:
            is_user, is_agent = '"type":"user"' in line, '"type":"assistant"' in line
            if not (is_user or is_agent):
                if '"type":"ai-title"' in line:
                    try:
                        title = json.loads(line).get("aiTitle") or title
                    except ValueError:
                        pass
                continue
            if is_user and '"tool_result"' in line and '"type":"assistant"' not in line[:200]:
                continue
            try:
                e = json.loads(line)
                content = e["message"]["content"]
            except (ValueError, KeyError, TypeError):
                continue
            kind = e.get("type")
            if e.get("isSidechain") or kind not in ("user", "assistant"):
                continue
            if kind == "assistant":
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip():
                            said.append(b["text"].strip())
                continue
            if e.get("isMeta") or e.get("isCompactSummary"):
                continue
            texts, images = [], 0
            if isinstance(content, str):
                texts = [content]
            elif isinstance(content, list):
                if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    continue
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "text":
                        texts.append(b.get("text") or "")
                    elif isinstance(b, dict) and b.get("type") == "image":
                        images += 1
            text = "\n".join(t for t in (clean(t) for t in texts) if t).strip()
            if not text:
                continue
            if n_typed == 0 and text.startswith(MACHINE):
                machine = True
            n_typed += 1
            if not text.startswith(MACHINE):
                before = "\n".join(said)[-7000:]          # as much of the agent's last message as the manager itself reads
                out.append({"uuid": e.get("uuid") or f"{path}:{n_typed}", "sid": e.get("sessionId") or "", "at": e.get("timestamp") or "", "cwd": e.get("cwd") or "",
                            "entry": e.get("entrypoint") or "", "source": str(e.get("promptSource") or e.get("origin") or ""), "first": n_typed == 1,
                            "agent_said": before, "he_said": text[:6000], "images": images})
            said = []
    return ([] if machine else out), title


def manager_worded():
    """Sentences the manager offered him as ready answers (remembered in drafted.json): a message made only of those is his decision in the manager's words."""
    keep = DB.parent / "drafted.json"
    try:
        known = set(json.load(open(keep)))
    except (OSError, ValueError):
        known = set()
    squash = lambda t: " ".join(str(t).split()).lower()
    try:
        for m in json.load(open(DB.parent.parent / "manager-thread.json")):
            for n in (m.get("card") or {}).get("needs") or []:
                for o in n.get("options") or []:
                    known.add(squash(o.get("say", "")))
            if m.get("kind") == "ask" and m.get("answer") and m.get("state") == "answered":
                pass
    except (OSError, ValueError):
        pass
    known.discard("")
    try:
        json.dump(sorted(known), open(keep, "w"))
    except OSError:
        pass
    return known, squash


def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB)
    db.executescript("""
      create table if not exists files(path text primary key, mtime real, size integer);
      create table if not exists precedents(uuid text primary key, sid text, at text, cwd text, project text, title text, entry text, source text, first integer,
                                            agent_said text, he_said text, images integer);
      create virtual table if not exists search using fts5(agent_said, he_said, project, uuid unindexed, tokenize='porter unicode61');
    """)
    if "--stats" not in sys.argv:
        seen = {} if "--all" in sys.argv else {p: (m, s) for p, m, s in db.execute("select path, mtime, size from files")}
        files = [p for p in ROOT.glob("*/*.jsonl")]
        t0, done, added = time.time(), 0, 0
        for p in sorted(files, key=lambda x: x.stat().st_mtime):
            st = p.stat()
            if seen.get(str(p)) == (st.st_mtime, st.st_size):
                continue
            rows, title = read(p)
            project = p.parent.name
            for r in rows:
                if "/scratch" in r["cwd"] or r["cwd"].startswith("/private/tmp"):         # throwaway test agents
                    continue
                if r["entry"] == "sdk-cli":         # a scheduled job's instructions (the Slack responder, the daily brief), not him typing
                    continue
                cur = db.execute("insert or ignore into precedents values (?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (r["uuid"], r["sid"], r["at"], r["cwd"], project, title, r["entry"], r["source"], int(r["first"]), r["agent_said"], r["he_said"], r["images"]))
                if cur.rowcount:
                    db.execute("insert into search(agent_said, he_said, project, uuid) values (?,?,?,?)", (r["agent_said"], r["he_said"], os.path.basename(r["cwd"]) or project, r["uuid"]))
                    added += 1
            db.execute("insert or replace into files values (?,?,?)", (str(p), st.st_mtime, st.st_size))
            done += 1
            if done % 25 == 0:
                db.commit()
                print(f"  {done} conversations read, {added} messages added, {time.time() - t0:.0f}s", flush=True)
        db.commit()
        print(f"read {done} conversations in {time.time() - t0:.0f}s; {added} new messages", flush=True)
    known, squash = manager_worded()
    gone = [u for u, he in db.execute("select uuid, he_said from precedents") if (lambda ls: ls and all(l in known for l in ls))([squash(l) for l in he.split("\n") if l.strip()])]
    for u in gone:
        db.execute("delete from precedents where uuid = ?", (u,))
        db.execute("delete from search where uuid = ?", (u,))
    db.commit()
    if gone:
        print(f"left out {len(gone)} answers that were the manager's ready-made wording", flush=True)
    n, he, ag, lo, hi = db.execute("select count(*), sum(length(he_said)), sum(length(agent_said)), min(at), max(at) from precedents").fetchone()
    replies = db.execute("select count(*), sum(length(he_said)), sum(length(agent_said)) from precedents where first = 0").fetchone()
    print(f"library: {n} messages he typed ({he or 0:,} characters), from {str(lo)[:10]} to {str(hi)[:10]}")
    print(f"  replies to something an agent said: {replies[0]} ({replies[1] or 0:,} characters of his, {replies[2] or 0:,} of the agents' words before them)")
    print(f"  opening instructions: {n - replies[0]}")
    for row in db.execute("select entry, count(*) from precedents group by entry order by 2 desc"):
        print(f"  typed in {row[0] or 'unknown'}: {row[1]}")
    for row in db.execute("select substr(cwd, 1, 70), count(*) from precedents group by cwd order by 2 desc limit 12"):
        print(f"  {row[1]:>5}  {row[0]}")


if __name__ == "__main__":
    main()
