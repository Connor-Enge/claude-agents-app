"""Tests for accounts and the engines seam. Run from the repository folder:

    python3 server/tests/test_accounts.py

Everything happens in a throwaway home folder: nothing of the real ~/.claude or ~/.claude/vibe is read or
written, no tmux server is started, and no model is run (the one headless run is intercepted)."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
TMP = os.path.realpath(tempfile.mkdtemp(prefix="vibe-accounts-test-"))
os.environ["HOME"] = TMP                          # before anything computes its paths from the home folder
os.environ["VIBE_TMUX_SOCKET"] = "vibe-unit-accounts"
os.environ["VIBE_HOME"] = TMP
sys.dont_write_bytecode = True

loader = importlib.machinery.SourceFileLoader("vibe", str(REPO / "launcher/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
loader.exec_module(vibe)
vibe.ghostty_terms = lambda: {}                   # never ask Ghostty from a test
vibe.CACHE.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(REPO / "server"))
sys.path.insert(0, str(HERE))
import accounts  # noqa: E402
import dashboard  # noqa: E402
import engines  # noqa: E402
import fake_engine  # noqa: E402

engines.bind(vibe)
CLAUDE = engines.get("claude")
DEFAULT_HOME = Path(TMP) / ".claude"
SID = "11111111-2222-3333-4444-555555555555"


def session_file(home, pid, sid, name, status="idle"):
    (home / "sessions").mkdir(parents=True, exist_ok=True)
    (home / "sessions" / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "cwd": TMP, "name": name, "nameSource": "user",
                                                               "status": status, "kind": "interactive", "entrypoint": "cli",
                                                               "updatedAt": time.time() * 1000 - 5000}))


def write_accounts(lst, manager="default"):
    dashboard.ACCOUNTS.parent.mkdir(parents=True, exist_ok=True)
    dashboard.ACCOUNTS.write_text(json.dumps({"accounts": lst, "manager": manager}))


class Base(unittest.TestCase):
    def setUp(self):
        for p in (dashboard.ACCOUNTS, ):
            if p.exists():
                p.unlink()
        for d in (DEFAULT_HOME, Path(TMP) / ".claude-accounts", Path(TMP) / "fake-home"):
            shutil.rmtree(d, ignore_errors=True)
        DEFAULT_HOME.mkdir(parents=True)
        self.hub = dashboard.Hub(vibe)

    def fresh(self):
        self.hub._rows = (0.0, [])
        return self.hub.rows()


class NoFile(Base):
    def test_one_default_account(self):
        accs = self.hub.accounts()
        self.assertEqual([(a["id"], a["name"], a["engine"]) for a in accs], [("default", "Default", "claude")])
        self.assertEqual(accs[0]["home"], os.path.realpath(DEFAULT_HOME))
        self.assertEqual(CLAUDE.env(accs[0]), {})
        self.assertEqual(self.hub.claude_env(), {})

    def test_commands_are_exactly_the_old_ones(self):
        """The default account's start commands are character for character what the app typed before engines."""
        acc, q = self.hub.account(), __import__("shlex").quote
        rules, note, sid, label = "/x/rules 1.txt", "/x/n.txt", "abc-123", "Mockup: a page"
        old_rules = f" --append-system-prompt-file {q(rules)}"
        cases = [
            (CLAUDE.start_command(acc, label, TMP, prompt_file=note, extra=CLAUDE.rules_option(rules)),
             f'claude -n {q(label)}{old_rules} "$(cat {q(note)})"'),                                  # a starter
            (CLAUDE.start_command(acc, "t", TMP, resume=sid, extra=CLAUDE.rules_option(rules)), f"claude --resume {q(sid)}{old_rules}"),   # reopen, move
            (CLAUDE.start_command(acc, label, TMP, resume=sid, fork=True, extra=CLAUDE.rules_option(rules)),
             f"claude --resume {q(sid)} --fork-session -n {q(label)}{old_rules}"),                   # continue here
            (CLAUDE.start_command(acc, "Manager", TMP, prompt_file=note), f'claude -n Manager "$(cat {q(note)})"'),
            (CLAUDE.start_command(acc, "deals filters", TMP, extra=(CLAUDE.rules_option(rules) + " " + CLAUDE.worktree_option("deals-filters"))),
             f"claude -n {q('deals filters')}{old_rules} -w deals-filters"),                         # blank agent, crowded repo (was: vibe new)
        ]
        for got, want in cases:
            self.assertEqual(got, want)

    def test_list_and_read_like_before(self):
        session_file(DEFAULT_HOME, os.getpid(), SID, "zz default one")
        proj = DEFAULT_HOME / "projects" / "-tmp"
        proj.mkdir(parents=True)
        shutil.copy(HERE / "fixtures/claude-transcript.jsonl", proj / f"{SID}.jsonl")
        rows = self.fresh()
        self.assertEqual([(a["title"], a["account"], a["plan"]) for a in rows], [("zz default one", "default", "")])
        st = self.hub.scan(SID)
        self.assertEqual(st["said"], "Done. See [the page](http://localhost:3000/deals) and `/tmp/deals.html`.")
        self.assertEqual([t["role"] for t in list(st["turns"])], ["you"])
        self.assertIn("http://localhost:3000/deals", st["links"])
        self.assertEqual(st["seen"], ["/tmp/deals.html"])
        row = self.hub.row(rows[0])
        self.assertEqual((row["account"], row["plan"]), ("default", ""))
        self.assertIn("questions", row["features"])
        self.hub.index_past()
        self.assertEqual([(e["sid"], e["title"], e["plan"]) for e in self.hub.past], [(SID, "Speed up the deals page", "")])


class TwoClaudeAccounts(Base):
    def setUp(self):
        super().setUp()
        self.work = Path(TMP) / ".claude-accounts" / "work"
        self.work.mkdir(parents=True)
        write_accounts([{"id": "work", "name": "Work", "engine": "claude", "home": "~/.claude-accounts/work"}])

    def test_env_and_commands(self):
        acc = self.hub.account("work")
        self.assertEqual(CLAUDE.env(acc), {"CLAUDE_CONFIG_DIR": os.path.realpath(self.work)})
        cmd = CLAUDE.start_command(acc, "zz x", TMP)
        self.assertEqual(cmd, f"CLAUDE_CONFIG_DIR={os.path.realpath(self.work)} claude -n 'zz x'")
        self.assertEqual(CLAUDE.env(self.hub.account()), {}, "the default still sets nothing")

    def test_default_folder_given_as_an_account_still_sets_nothing(self):
        """Claude Code treats CLAUDE_CONFIG_DIR=~/.claude differently from no variable, so it is never passed."""
        self.assertEqual(CLAUDE.env({"home": str(DEFAULT_HOME)}), {})

    def test_agents_from_both_accounts_with_their_plan(self):
        session_file(DEFAULT_HOME, os.getpid(), "aaaa", "zz on default")
        session_file(self.work, os.getppid(), SID, "zz on work", status="busy")
        rows = self.fresh()
        got = {a["title"]: (a["account"], a["plan"], a["group"]) for a in rows}
        self.assertEqual(got, {"zz on default": ("default", "Default", "waiting"), "zz on work": ("work", "Work", "working")})

    def test_transcript_and_history_come_from_the_right_folder(self):
        session_file(self.work, os.getppid(), SID, "zz on work")
        (self.work / "projects" / "-tmp").mkdir(parents=True)
        path = self.work / "projects" / "-tmp" / f"{SID}.jsonl"
        lines = (HERE / "fixtures/claude-transcript.jsonl").read_text().splitlines(True)
        path.write_text("".join(lines[:2]))
        self.fresh()
        self.assertEqual(self.hub.transcript_path(SID), path)
        st = self.hub.scan(SID)
        self.assertEqual(st["cur"]["text"], "Looking at it.")
        with open(path, "a") as f:                  # it carries on: only the new lines are read
            f.write("".join(lines[2:]))
        st = self.hub.scan(SID)
        self.assertEqual(st["said"].split(".")[0], "Done")
        self.assertEqual(st["offset"], path.stat().st_size)
        self.hub.index_past()
        self.assertEqual([(e["sid"], e["account"], e["plan"]) for e in self.hub.past], [(SID, "work", "Work")])

    def test_manager_runs_on_its_account(self):
        write_accounts([{"id": "work", "name": "Work", "engine": "claude", "home": "~/.claude-accounts/work"}], manager="work")
        seen = {}
        real = subprocess.run

        def fake_run(cmd, **kw):
            seen.update(cmd=cmd, env=kw.get("env"))
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "ok", "total_cost_usd": 0}), "")
        dashboard.subprocess.run = fake_run
        try:
            self.assertEqual(self.hub.read_run("hello"), "ok")
        finally:
            dashboard.subprocess.run = real
        self.assertEqual(seen["env"].get("CLAUDE_CONFIG_DIR"), os.path.realpath(self.work))
        self.assertEqual(self.hub.manager_account()["id"], "work")

    def test_account_actions(self):
        (DEFAULT_HOME / "settings.json").write_text('{"model": "fable"}')
        (DEFAULT_HOME / "CLAUDE.md").write_text("# rules")
        r = self.hub.act("account-add", {"name": "Personal Max", "copy": True})
        self.assertNotIn("error", r, r)
        home = Path(TMP) / ".claude-accounts" / "personal-max"
        self.assertEqual((home / "settings.json").read_text(), '{"model": "fable"}')
        self.assertTrue((home / "CLAUDE.md").exists())
        self.assertIn("error", self.hub.act("account-add", {"name": "personal max"}), "names are unique")
        self.assertEqual([a["name"] for a in self.hub.accounts()], ["Default", "Work", "Personal Max"])
        self.assertNotIn("error", self.hub.act("account-rename", {"id": "personal-max", "name": "Home"}))
        self.assertNotIn("error", self.hub.act("account-manager", {"id": "personal-max"}))
        self.assertEqual(self.hub.manager_account()["name"], "Home")
        self.assertIn("error", self.hub.act("account-remove", {"id": "default"}))
        session_file(self.work, os.getppid(), SID, "zz on work")
        self.fresh()
        self.assertIn("error", self.hub.act("account-remove", {"id": "work"}), "an account with a running agent stays")
        self.assertNotIn("error", self.hub.act("account-remove", {"id": "personal-max"}))
        self.assertTrue(home.is_dir(), "removing never deletes the folder")
        self.assertEqual(self.hub.manager_account()["id"], "default", "the manager goes back to the default")
        saved = json.loads(dashboard.ACCOUNTS.read_text())
        self.assertEqual([a["id"] for a in saved["accounts"]], ["default", "work"])
        self.assertEqual(saved["accounts"][1]["home"], "~/.claude-accounts/work")

    def test_state_lists_accounts(self):
        self.hub.signin["work"] = {"in": False, "who": "", "plan": "", "at": 0}
        st = self.hub.state()
        self.assertEqual([(a["id"], a["home"], a["signin"]) for a in st["accounts"]],
                         [("default", "~/.claude", None), ("work", "~/.claude-accounts/work", {"in": False, "who": "", "plan": "", "at": 0})])
        self.assertEqual(st["manager_account"], "default")


class SecondEngine(Base):
    """A pretend engine is registered and given an account: it lists, reads and shows history through the
    same core code, and the page is told what it can't do."""
    def setUp(self):
        super().setUp()
        engines.register(fake_engine)
        engines.bind(vibe)
        self.home = Path(TMP) / "fake-home"
        (self.home / "live").mkdir(parents=True)
        (self.home / "chats").mkdir()
        (self.home / "live" / "1.json").write_text(json.dumps({"pid": os.getpid(), "sid": "f-1", "cwd": TMP, "title": "zz pretend", "busy": False}))
        (self.home / "chats" / "f-1.jsonl").write_text(json.dumps({"who": "you", "text": "hello", "at": 1}) + "\n"
                                                       + json.dumps({"who": "agent", "text": "Hi, see https://example.com/x", "at": 2}) + "\n")
        write_accounts([{"id": "pretend", "name": "Pretend Pro", "engine": "fake", "home": str(self.home)}])

    def tearDown(self):
        engines.unregister("fake")

    def test_it_plugs_in(self):
        rows = self.fresh()
        a = next(x for x in rows if x["title"] == "zz pretend")
        self.assertEqual((a["account"], a["plan"], a["engine"]), ("pretend", "Pretend Pro", "fake"))
        st = self.hub.scan("f-1")
        self.assertEqual((st["said"], st["asked"]), ("Hi, see https://example.com/x", "hello"))
        row = self.hub.row(a)
        self.assertEqual(row["features"], [])
        self.assertIsNone(row["ask"], "no live questions are read off its screen")
        self.assertEqual(row["snippet"], "Hi, see https://example.com/x")
        self.assertEqual(self.hub.agent(a["pid"])["links"][0]["url"], "https://example.com/x")
        self.hub.index_past()
        self.assertEqual([(e["sid"], e["plan"]) for e in self.hub.past], [("f-1", "Pretend Pro")])
        self.assertEqual(fake_engine.start_command(self.hub.account("pretend"), "zz", TMP, resume="f-1"),
                         f"FAKE_HOME={self.home} fake-agent --name zz --resume f-1")

    def test_manager_cannot_move_to_it(self):
        self.assertIn("error", self.hub.act("account-manager", {"id": "pretend"}))

    def test_registry_refuses_an_incomplete_engine(self):
        bad = type(sys)("bad")
        bad.NAME = "bad"
        with self.assertRaises(ValueError):
            engines.register(bad)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
