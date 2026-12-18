"""Tests for the Gemini CLI engine (server/engines/gemini.py). Run from the repository folder:

    python3 server/tests/test_gemini.py

Everything happens in a throwaway home folder: nothing of the real ~/.gemini, ~/.claude or ~/.claude/vibe is
read or written, no tmux server is started and no model is run. The conversation files in fixtures/ are in
Gemini CLI's real storage format: gemini-real.jsonl was written by Gemini CLI on a signed-in account
(a harmless "make hello.txt" run, paths replaced), gemini-mock.jsonl by Gemini CLI 0.71.1 talking to a
stand-in model on this Mac (see docs/gemini.md), gemini-legacy.json is the same conversation as
gemini-real.jsonl in the single-document layout older Gemini versions wrote. The screens in
fixtures/gemini-screen-*.txt were captured from Gemini CLI 0.71.1 running in tmux."""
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
TMP = os.path.realpath(tempfile.mkdtemp(prefix="vibe-gemini-test-"))
os.environ["HOME"] = TMP                          # before anything computes its paths from the home folder
os.environ["VIBE_TMUX_SOCKET"] = "vibe-unit-gemini"
os.environ["VIBE_HOME"] = TMP
sys.dont_write_bytecode = True

loader = importlib.machinery.SourceFileLoader("vibe", str(REPO / "launcher/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
loader.exec_module(vibe)
vibe.ghostty_terms = lambda: {}                   # never ask Ghostty from a test
vibe.CACHE.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(REPO / "server"))
import dashboard  # noqa: E402
import engines  # noqa: E402
from engines import common  # noqa: E402

engines.bind(vibe)
G = engines.get("gemini")
FX = HERE / "fixtures"
REAL_SID = "d494ff28-2cfa-4e21-9625-03a24bd003de"
MOCK_SID = "0aaaaaaa-1111-4222-8333-444444444444"
NODE = shutil.which("node") or shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin")


def write_accounts(lst, manager="default"):
    dashboard.ACCOUNTS.parent.mkdir(parents=True, exist_ok=True)
    dashboard.ACCOUNTS.write_text(json.dumps({"accounts": lst, "manager": manager}))


def place(data_dir, cwd, short, fixture, sid8, stamp="2026-11-19T20-42"):
    """Put a fixture where Gemini keeps it: tmp/<short>/chats/session-<stamp>-<sid8>.jsonl, with the project files."""
    pd = Path(data_dir) / "tmp" / short
    (pd / "chats").mkdir(parents=True, exist_ok=True)
    (pd / ".project_root").write_text(cwd)
    reg = Path(data_dir) / "projects.json"
    projects = json.loads(reg.read_text())["projects"] if reg.exists() else {}
    projects[cwd] = short
    reg.write_text(json.dumps({"projects": projects}))
    dest = pd / "chats" / f"session-{stamp}-{sid8}{Path(fixture).suffix}"
    shutil.copy(FX / fixture, dest)
    return dest


def fresh_state(path):
    return G.read(path, common.new_scan())


def shape(st):
    """What the page is drawn from, without times that differ between two reads."""
    turns = list(st["turns"]) + ([st["cur"]] if st["cur"] else [])
    return ([(t["role"], t["text"], t.get("steps"), t.get("tools"), t.get("stopped"),
              [(e["k"], e.get("what"), e.get("out")) for e in t.get("events", [])]) for t in turns],
            st["said"], st["asked"], st["now"], st["files"], list(st["links"]), st["seen"], st["steps"], st["prompts"],
            st["model"], st["ctx"], st["out"], st["title"])


class Base(unittest.TestCase):
    def setUp(self):
        if dashboard.ACCOUNTS.exists():
            dashboard.ACCOUNTS.unlink()
        for d in (Path(TMP) / ".gemini", Path(TMP) / ".claude-accounts", Path(TMP) / ".claude", Path(TMP) / "work"):
            shutil.rmtree(d, ignore_errors=True)
        (Path(TMP) / ".claude").mkdir()
        (Path(TMP) / "work").mkdir()
        self.cwd = str(Path(TMP) / "work")
        G._paths.clear(), G._past.clear(), G._procs.clear(), G._since.clear(), G._tails.clear()


class Accounts(Base):
    def test_default_sets_nothing(self):
        acc = {"home": "~/.gemini"}
        self.assertEqual(G.env(acc), {})
        self.assertEqual(G.data(acc), Path(TMP) / ".gemini")
        self.assertEqual(G.env({"home": TMP}), {}, "the home folder itself is the default too: never passed")

    def test_other_account_has_its_own_folder(self):
        acc = {"home": str(Path(TMP) / ".claude-accounts" / "work-gemini")}
        self.assertEqual(G.env(acc), {"GEMINI_CLI_HOME": str(Path(TMP) / ".claude-accounts" / "work-gemini")})
        self.assertEqual(G.data(acc), Path(TMP) / ".claude-accounts" / "work-gemini" / ".gemini")
        named = {"home": str(Path(TMP) / "other" / ".gemini")}          # a .gemini folder given directly
        self.assertEqual(G.env(named), {"GEMINI_CLI_HOME": str(Path(TMP) / "other")})

    def test_signed_in_from_its_files(self):
        acc = {"home": str(Path(TMP) / ".claude-accounts" / "g")}
        d = G.data(acc)
        d.mkdir(parents=True)
        self.assertEqual(G.signed_in(acc), {"in": False, "who": "", "plan": ""})
        (d / "settings.json").write_text(json.dumps({"security": {"auth": {"selectedType": "gemini-api-key"}}}))
        self.assertEqual(G.signed_in(acc), {"in": True, "who": "an API key", "plan": ""})
        (d / "oauth_creds.json").write_text("{}")
        (d / "google_accounts.json").write_text(json.dumps({"active": "person@example.com", "old": []}))
        self.assertEqual(G.signed_in(acc), {"in": True, "who": "person@example.com", "plan": ""})

    def test_adding_accounts_in_the_app(self):
        """The first Gemini account uses Gemini's own ~/.gemini (nothing set); a second one gets a folder of its own."""
        hub = dashboard.Hub(vibe)
        r = hub.act("account-add", {"name": "Google Pro", "engine": "gemini"})
        self.assertNotIn("error", r, r)
        r = hub.act("account-add", {"name": "Google Work", "engine": "gemini"})
        self.assertNotIn("error", r, r)
        accs = {a["name"]: a for a in hub.accounts()}
        self.assertEqual(accs["Google Pro"]["home"], os.path.realpath(Path(TMP) / ".gemini"))
        self.assertEqual(G.env(accs["Google Pro"]), {})
        self.assertEqual(accs["Google Work"]["home"], os.path.realpath(Path(TMP) / ".claude-accounts" / "google-work"))
        self.assertIn("error", hub.act("account-manager", {"id": accs["Google Pro"]["id"]}), "the manager stays on Claude")
        self.assertIn({"name": "gemini", "label": "Gemini", "copy": []}, hub.state()["engines"], "nothing to copy: Settings shows no switch")


class Commands(Base):
    def test_new_agent(self):
        acc = {"home": str(Path(TMP) / ".claude-accounts" / "g")}
        cmd = G.start_command(acc, "zz deals: filters", self.cwd)
        pre = f"GEMINI_CLI_HOME={Path(TMP) / '.claude-accounts' / 'g'} CLI_TITLE='zz deals: filters' VIBE_TITLE=zz%20deals%3A%20filters "
        self.assertTrue(cmd.startswith(pre + "gemini --session-id "), cmd)
        self.assertTrue(G.UUID.match(cmd.split("--session-id ")[1].split()[0]))
        cmd = G.start_command({"home": "~/.gemini"}, "zz", self.cwd, prompt_file="/x/first note.txt", extra=G.rules_option("/x/r.txt"))
        self.assertTrue(cmd.startswith("CLI_TITLE=zz VIBE_TITLE=zz gemini --session-id "), cmd)
        self.assertTrue(cmd.endswith(""" -i "$(cat '/x/first note.txt')\""""), cmd)
        self.assertEqual(G.rules_option("/x/r.txt"), "")
        self.assertEqual(G.worktree_option("x"), "")

    def test_reopen_and_copy(self):
        acc = {"home": "~/.gemini"}
        self.assertEqual(G.start_command(acc, "t", self.cwd, resume=MOCK_SID, prompt_file="/x/n.txt"),
                         f"CLI_TITLE=t VIBE_TITLE=t gemini --resume {MOCK_SID}", "no -i on a reopened conversation")
        src = place(G.data(acc), self.cwd, "work", "gemini-mock.jsonl", MOCK_SID[:8])
        before = src.read_bytes()
        cmd = G.start_command(acc, "t", self.cwd, resume=MOCK_SID, fork=True)
        new = cmd.split("--resume ")[1]
        self.assertNotEqual(new, MOCK_SID)
        self.assertEqual(src.read_bytes(), before, "the original is untouched")
        copy = G.transcript_path(acc, new)
        self.assertTrue(copy and copy.name.endswith(f"-{new[:8]}.jsonl"), copy)
        self.assertEqual(json.loads(copy.read_text().splitlines()[0])["sessionId"], new)
        a, b = fresh_state(src), fresh_state(copy)
        self.assertEqual(shape(a), shape(b), "the copy holds the whole conversation")


class Reading(Base):
    def test_real_conversation(self):
        acc = {"home": "~/.gemini"}
        path = place(G.data(acc), self.cwd, "work", "gemini-real.jsonl", REAL_SID[:8])
        self.assertEqual(G.transcript_path(acc, REAL_SID), path)
        st = fresh_state(path)
        self.assertEqual([t["role"] for t in st["turns"]] + [st["cur"]["role"]], ["you", "agent", "you", "agent"])
        self.assertEqual(st["turns"][0]["text"], "Create hello.txt containing the single word hi, then run `cat hello.txt`, then answer in one short sentence.")
        self.assertEqual(st["turns"][1]["tools"], {"edits": 1, "commands": 1})
        self.assertEqual([e["what"] for e in st["turns"][1]["events"] if e["k"] == "tool"], ["Writing hello.txt", "Display the contents of hello.txt"])
        self.assertTrue([e for e in st["turns"][1]["events"] if e["k"] == "tool"][0]["out"].startswith("Successfully created and wrote"))
        self.assertEqual((st["said"], st["asked"], st["now"]), ("hi", "What word did you put in the file? One word.", ""))
        self.assertEqual(st["files"], [os.path.join(self.cwd, "hello.txt")])
        self.assertEqual((st["model"], st["steps"], st["prompts"]), ("gemini-4-neon", 2, 2))
        self.assertEqual(G.model_label(st["model"]), "Gemini 4 Neon")

    def test_reading_on_is_the_same_as_reading_once(self):
        """Gemini writes the same message again as it changes: reading a few lines at a time gives the same result
        as reading the finished file, at every point along the way."""
        for fixture, sid in (("gemini-real.jsonl", REAL_SID), ("gemini-mock.jsonl", MOCK_SID)):
            src = (FX / fixture).read_bytes().splitlines(True)
            path = place(G.data({"home": "~/.gemini"}), self.cwd, "work", fixture, sid[:8])
            path.write_bytes(b"")
            st = common.new_scan()
            for i, line in enumerate(src):
                with open(path, "ab") as f:
                    f.write(line[:len(line) // 2])          # half a line: nothing changes until the rest arrives
                G.read(path, st)
                with open(path, "ab") as f:
                    f.write(line[len(line) // 2:])
                G.read(path, st)
                self.assertEqual(shape(st), shape(fresh_state(path)), f"{fixture} after line {i + 1}")
            self.assertEqual(st["offset"], path.stat().st_size)

    def test_tools_links_title_and_a_reopened_session(self):
        path = place(G.data({"home": "~/.gemini"}), self.cwd, "work", "gemini-mock.jsonl", MOCK_SID[:8])
        st = fresh_state(path)
        self.assertEqual(st["title"], "Try the shell and file tools")
        self.assertEqual([t["text"] for t in st["turns"] if t["role"] == "you"],
                         ["hello, please be slow\nsecond line", "please use a tool", "please touch a file", "after resume"],
                         "a request he stopped is taken out by Gemini itself, and so is not shown")
        self.assertIn("http://localhost:3000/deals", st["links"])
        self.assertEqual(st["links"]["http://localhost:3000/deals"]["label"], "the page")
        self.assertEqual(st["seen"], [os.path.join(self.cwd, "notes.html")])
        self.assertEqual(st["files"], [os.path.join(self.cwd, "zz-mock.txt")])
        self.assertEqual(st["said"], "Mock reply to: after resume")

    def test_rewind_and_removed_messages(self):
        path = place(G.data({"home": "~/.gemini"}), self.cwd, "work", "gemini-real.jsonl", REAL_SID[:8])
        st = fresh_state(path)
        second = next(json.loads(x)["id"] for x in path.read_text().splitlines() if '"What word did you put' in x)
        with open(path, "a") as f:                  # the way Gemini writes /rewind: everything from that message on goes
            f.write(json.dumps({"$rewindTo": second}, separators=(",", ":")) + "\n")
        G.read(path, st)
        self.assertEqual([t["role"] for t in st["turns"]] + ([st["cur"]["role"]] if st["cur"] else []), ["you", "agent"])
        self.assertEqual(st["asked"].split(",")[0], "Create hello.txt containing the single word hi")

    def test_a_file_rewritten_through_a_new_one(self):
        """Gemini replaces an unreadable file by writing a new one and renaming it over: read again from the start."""
        path = place(G.data({"home": "~/.gemini"}), self.cwd, "work", "gemini-real.jsonl", REAL_SID[:8])
        st = fresh_state(path)
        lines = path.read_text().splitlines(True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(lines[:4]))
        os.replace(tmp, path)
        G.read(path, st)
        self.assertEqual(shape(st), shape(fresh_state(path)))
        self.assertEqual(st["asked"].split(",")[0], "Create hello.txt containing the single word hi")

    def test_older_single_file_layout(self):
        acc = {"home": "~/.gemini"}
        path = place(G.data(acc), self.cwd, "work", "gemini-legacy.json", REAL_SID[:8])
        self.assertEqual(G.transcript_path(acc, REAL_SID), path)
        st = fresh_state(path)
        self.assertEqual(shape(st)[1:3], ("hi", "What word did you put in the file? One word."))
        doc = json.loads(path.read_text())          # the older Gemini rewrote the whole file every turn
        doc["messages"].append({"id": "x1", "timestamp": "2026-11-19T20:50:00.000Z", "type": "user", "content": [{"text": "And now?"}]})
        time.sleep(0.01)
        path.write_text(json.dumps(doc, indent=2))
        G.read(path, st)
        self.assertEqual((st["asked"], st["now"], st["prompts"]), ("And now?", "Thinking", 3))

    def test_working_or_waiting_from_the_file(self):
        path = place(G.data({"home": "~/.gemini"}), self.cwd, "work", "gemini-mock.jsonl", MOCK_SID[:8])
        self.assertEqual(G._tail_state(path), ("waiting", ""))
        lines = path.read_text().splitlines(True)
        upto = lambda needle: "".join(lines[:max(i for i, x in enumerate(lines) if needle in x) + 1])
        path.write_text(upto('"text":"please touch a file"'))
        self.assertEqual(G._tail_state(path)[0], "working", "his message is in, no reply yet")
        path.write_text(upto('"status":"scheduled"'))
        self.assertEqual(G._tail_state(path), ("working", "Writing zz-mock.txt"), "a step is under way (or waits for his OK)")


class Screens(Base):
    def screen(self, name):
        return (FX / f"gemini-screen-{name}.txt").read_text().splitlines()

    def test_input_box(self):
        self.assertEqual(G.prompt_box(self.screen("ready")), "", "an empty box shows hint text")
        self.assertEqual(G.prompt_box(self.screen("typed")), "hello, please be slow\nsecond line")
        self.assertIsNone(G.prompt_box(self.screen("trust")), "no input box while it asks to trust the folder")
        self.assertIsNone(G.prompt_box(self.screen("signin")))
        self.assertIsNone(G.prompt_box(self.screen("approval")), "no input box while it asks for an OK")
        self.assertEqual(G.prompt_box(self.screen("working")), "", "the box stays open while it works")

    def test_the_app_reads_a_gemini_box(self):
        hub = dashboard.Hub(vibe)
        real = hub.v.tmux
        hub.v.tmux = lambda *a: "\n".join(self.screen("typed")) if a[0] == "capture-pane" else real(*a)
        try:
            self.assertEqual(hub.prompt_box("zz-g", "gemini"), "hello, please be slow\nsecond line")
            self.assertIsNone(hub.prompt_box("zz-g", "claude"), "a Claude agent's box is still read the Claude way")
        finally:
            hub.v.tmux = real


@unittest.skipUnless(NODE, "needs node, to run a stand-in gemini process")
class Running(Base):
    """A stand-in `gemini` process (node running a file called gemini) under a Gemini account: the app finds it,
    knows its account, title, folder and conversation, and reads it like any agent."""
    def setUp(self):
        super().setUp()
        self.home = Path(TMP) / ".claude-accounts" / "work-gemini"
        write_accounts([{"id": "work-gemini", "name": "Google Work", "engine": "gemini", "home": str(self.home)}])
        self.path = place(self.home / ".gemini", self.cwd, "work", "gemini-mock.jsonl", MOCK_SID[:8])
        fake = Path(TMP) / "bin" / "gemini"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text("setInterval(() => {}, 1000);\n")
        cmd = G.start_command({"home": str(self.home)}, "zz gemini agent", self.cwd, resume=MOCK_SID)
        cmd = cmd.replace("gemini --resume", f"{NODE} {fake} --resume")
        self.proc = subprocess.Popen(["/bin/sh", "-c", "exec env " + cmd], cwd=self.cwd)
        time.sleep(0.6)
        self.hub = dashboard.Hub(vibe)

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait()

    def test_listed_read_and_in_history(self):
        self.hub._rows = (0.0, [])
        rows = [a for a in self.hub.rows() if a["engine"] == "gemini"]
        self.assertEqual([(a["pid"], a["sid"], a["title"], a["account"], a["plan"], a["group"], a["label"], a["cwd"]) for a in rows],
                         [(self.proc.pid, MOCK_SID, "zz gemini agent", "work-gemini", "Google Work", "waiting", "waiting for you", self.cwd)])
        st = self.hub.scan(MOCK_SID)
        self.assertEqual((st["said"], st["asked"]), ("Mock reply to: after resume", "after resume"))
        row = self.hub.row(rows[0])
        self.assertEqual(row["features"], [])
        self.assertEqual(row["snippet"], "Mock reply to: after resume")
        self.assertIsNone(row["ask"])
        self.hub.index_past()
        self.assertEqual([(e["sid"], e["title"], e["plan"], e["cwd"]) for e in self.hub.past],
                         [(MOCK_SID, "Try the shell and file tools", "Google Work", self.cwd)])
        self.assertEqual(G.sessions({"home": "~/.gemini"}), [], "not listed under another account")

    def test_working_while_his_message_waits_for_a_reply(self):
        with open(self.path, "a") as f:
            f.write('{"id":"zz1","timestamp":"2026-12-01T02:00:00.000Z","type":"user","content":[{"text":"next"}]}\n')
        self.hub._rows = (0.0, [])
        a = next(x for x in self.hub.rows() if x["engine"] == "gemini")
        self.assertEqual((a["group"], a["label"]), ("working", "working"))
        self.assertEqual(self.hub.scan(MOCK_SID)["now"], "Thinking")


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
