"""Tests for the Codex engine (engines/codex.py). Run from the repository folder:

    python3 server/tests/test_codex.py

Everything happens in a throwaway home folder: nothing of the real ~/.codex, ~/.claude or ~/.claude/vibe is
read or written, no tmux server is started and no model is run. The conversation files under
fixtures/codex/ are real Codex 0.167.2 recordings with every text and path replaced by a placeholder:
  interactive.jsonl       a person's session started by this app: an opening instruction from a file, working
                          rules added with developer_instructions, then a second message typed in (two turns)
  error-then-reply.jsonl  a reopened session whose first turn failed (the AWS sign-in had run out), then a reply
  tools.jsonl             an excerpt of a scripted `codex exec` run: commands, a GitHub call, a web lookup, a
                          file written with apply_patch, notes along the way and a final answer
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIX = HERE / "fixtures" / "codex"
TMP = os.path.realpath(tempfile.mkdtemp(prefix="vibe-codex-test-"))
os.environ["HOME"] = TMP                          # before anything computes its paths from the home folder
os.environ["VIBE_TMUX_SOCKET"] = "vibe-unit-codex"
os.environ["VIBE_HOME"] = TMP
os.environ.pop("AWS_CONFIG_FILE", None)
os.environ.pop("AWS_PROFILE", None)
sys.dont_write_bytecode = True

loader = importlib.machinery.SourceFileLoader("vibe", str(REPO / "launcher/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
loader.exec_module(vibe)
vibe.ghostty_terms = lambda: {}                   # never ask Ghostty from a test
vibe.CACHE.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(REPO / "server"))
import dashboard  # noqa: E402
import engines  # noqa: E402
from engines import codex, common  # noqa: E402

engines.bind(vibe)
SID = "01a22f4c-ab58-7b93-b6ea-5407700b8ecf"      # interactive.jsonl
SID_ERR = "01a22f44-05ab-71c0-9e31-23e5b9b26471"  # error-then-reply.jsonl
SID_EXEC = "01a1f1b9-b197-75f1-a764-c238372b8bd6" # tools.jsonl
CODEX_ACC = Path(TMP) / ".claude-accounts" / "zz-codex"

# What Codex 0.167.2 really shows at the foot of its terminal (recorded, folder names replaced).
IDLE = ["  >_ OpenAI Codex (v0.167.2)", "     ~/project", "", "› Reply with the word pong", "", "• pong", "",
        "  Worked for 1s • 5:43 PM", "", "› Ask Codex to do anything", "",
        "  openai.gpt-6.2-sol default · ~/project · Reply with pong", "  ← for agents · ? for shortcuts"]
TYPED = IDLE[:-4] + ["› Reply with the word pong", "", "  openai.gpt-6.2-sol default · ~/project", ""]
WORKING = IDLE[:4] + ["", "• Working (4s • esc to interrupt)", "", "› Ask Codex to do anything", "",
                      "  openai.gpt-6.2-sol default · ~/project", "  ← for agents · ? for shortcuts"]
MODEL_MENU = ["  Select Model and Effort", "", "› 1. GPT-6.1 Sol    Latest workhorse model for coding and everyday work.",
              "  2. GPT-6-Astra    Frontier intelligence for the most demanding work.", "↓", "  enter select · esc back"]
UPDATE = ["  Update available · 0.167.2 → 0.172.0", "› 1. Update now (runs `brew upgrade --cask codex`)", "  2. Skip",
          "  3. Skip until next version", "", "  enter continue · esc skip"]


def rollout(home, sid, fixture, upto=None, day="2026/11/30"):
    d = Path(home) / "sessions" / day
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"rollout-2026-11-30T17-51-23-{sid}.jsonl"
    lines = (FIX / fixture).read_text().splitlines(True)
    path.write_text("".join(lines[:upto] if upto else lines))
    return path


def write_accounts(lst):
    dashboard.ACCOUNTS.parent.mkdir(parents=True, exist_ok=True)
    dashboard.ACCOUNTS.write_text(json.dumps({"accounts": lst, "manager": "default"}))


def scan(path):
    return codex.read(path, common.new_scan())


class Reading(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(CODEX_ACC, ignore_errors=True)

    def test_two_turns_from_the_app(self):
        st = scan(rollout(CODEX_ACC, SID, "interactive.jsonl"))
        self.assertEqual([(t["role"], t["text"]) for t in st["turns"]],
                         [("you", "Reply with the word pong"), ("agent", "pong"), ("you", "Reply with the word pong")])
        self.assertEqual(st["cur"]["text"], "pong", "the latest reply is the one being built until he writes again")
        self.assertEqual((st["said"], st["asked"], st["prompts"], st["now"]), ("pong", "Reply with the word pong", 2, ""))
        self.assertEqual(st["model"], "openai.gpt-6.2-sol")
        self.assertGreater(st["ctx"], 1000)
        self.assertEqual(codex.model_label(st["model"]), "GPT-6.2 Sol")

    def test_the_working_rules_reached_codex(self):
        """The recorded start used rules_option(): Codex wrote the rules as their own instructions message."""
        kinds = []
        for line in (FIX / "interactive.jsonl").read_text().splitlines():
            e = json.loads(line)
            p = e["payload"]
            if e["type"] == "response_item" and p.get("role") == "developer":
                kinds += [m.get("provenance", {}).get("type") for m in p["internal_chat_message_metadata_passthrough"].get("content_item_metadata", [])]
        self.assertIn("developer_instructions", kinds)

    def test_reads_only_what_was_added(self):
        lines = (FIX / "interactive.jsonl").read_text().splitlines(True)
        path = rollout(CODEX_ACC, SID, "interactive.jsonl", upto=13)
        st = scan(path)
        self.assertEqual([t["role"] for t in st["turns"]], ["you"])
        self.assertEqual(st["cur"]["text"], "pong")
        with open(path, "a") as f:
            f.write("".join(lines[13:]))
        codex.read(path, st)
        self.assertEqual([t["role"] for t in st["turns"]], ["you", "agent", "you"])
        self.assertEqual(st["offset"], path.stat().st_size)
        before = st["seq"]
        codex.read(path, st)                       # nothing new: nothing changes
        self.assertEqual(st["seq"], before)
        path.write_text("".join(lines[:9]))         # the file was replaced by a shorter one: read again from the start
        codex.read(path, st)
        self.assertEqual([t["role"] for t in st["turns"]], ["you"])
        self.assertIsNone(codex.read(None, common.new_scan())["cur"])

    def test_half_written_last_line_waits(self):
        lines = (FIX / "interactive.jsonl").read_text().splitlines(True)
        n = next(i for i, x in enumerate(lines) if '"AgentMessage"' in x)
        path = rollout(CODEX_ACC, SID, "interactive.jsonl", upto=n)
        with open(path, "a") as f:
            f.write(lines[n][:40])
        st = scan(path)
        self.assertEqual(st["said"], "")
        with open(path, "a") as f:
            f.write(lines[n][40:])
        codex.read(path, st)
        self.assertEqual(st["cur"]["text"], "pong")

    def test_a_failed_turn_says_why(self):
        st = scan(rollout(CODEX_ACC, SID_ERR, "error-then-reply.jsonl"))
        roles = [(t["role"], t["text"][:34]) for t in st["turns"]]
        self.assertEqual(roles, [("you", "Reply with the word pong"), ("agent", "It stopped with an error: stream d"),
                                 ("you", "Reply with the word pong")])
        self.assertEqual(st["said"], "pong")

    def test_steps_files_links(self):
        st = scan(rollout(CODEX_ACC, SID_EXEC, "tools.jsonl"))
        self.assertEqual(st["asked"], "Check the notes file and write a short report.")
        reply = st["cur"]
        self.assertEqual(reply["text"], "Done. The report is at `notes/report.html` and the docs are at https://example.com/docs.")
        self.assertEqual(reply["notes"], ["I will read the notes first.", "Writing the report now."])
        self.assertEqual(reply["tools"], {"files read": 1, "searches": 1, "github calls": 1, "web lookups": 1, "edits": 1})
        self.assertEqual(st["steps"], 5)
        tools = [e for e in reply["events"] if e["k"] == "tool"]
        self.assertEqual([e["what"] for e in tools], ["Reading todo.md", "Searching the project", "Using github: pull request read",
                                                      "Reading example.com", "Editing files"])
        self.assertTrue(tools[0]["out"], "a command's output comes from its finished record")
        self.assertEqual(tools[2]["out"], "placeholder")
        self.assertTrue(tools[2].get("err"), "the GitHub call failed in the recording")
        self.assertEqual(st["files"], ["/Users/someone/project/notes/report.html"])
        self.assertEqual(tools[4]["path"], "/Users/someone/project/notes/report.html")
        self.assertIn("https://example.com/docs", st["links"])
        self.assertEqual(st["seen"], ["/Users/someone/project/notes/report.html"])
        self.assertEqual(st["effort"], "xhigh")


class Commands(unittest.TestCase):
    def test_start_commands(self):
        q = __import__("shlex").quote
        default, other = {"home": str(Path(TMP) / ".codex")}, {"home": str(CODEX_ACC)}
        base = "codex --no-daemon -c check_for_update_on_startup=false"
        self.assertEqual(codex.env(default), {}, "the default folder is never passed as a variable")
        self.assertEqual(codex.start_command(default, "zz one", TMP), f"VIBE_AGENT_TITLE='zz one' {base}")
        self.assertEqual(codex.start_command(other, "zz one", TMP, prompt_file="/x/n 1.txt"),
                         f"CODEX_HOME={CODEX_ACC} VIBE_AGENT_TITLE='zz one' {base} \"$(cat {q('/x/n 1.txt')})\"")
        self.assertEqual(codex.start_command(default, "t", TMP, resume=SID, extra=codex.rules_option("/x/rules 1.txt")),
                         f"VIBE_AGENT_TITLE=t codex resume --no-daemon -c check_for_update_on_startup=false "
                         f"-c developer_instructions=\"$(cat {q('/x/rules 1.txt')})\" {SID}")
        self.assertEqual(codex.start_command(default, "t", TMP, resume=SID, fork=True),
                         f"VIBE_AGENT_TITLE=t codex fork --no-daemon -c check_for_update_on_startup=false {SID}")
        self.assertEqual(codex.worktree_option("deals"), "--worktree")

    def test_rules_option_reads_back_the_file(self):
        """The shell turns the option into one argument holding the file's text, quotes and all."""
        f = Path(TMP) / "rules it's.txt"
        f.write_text('Say "hello".\nNever push.\n')
        out = __import__("subprocess").run(["/bin/sh", "-c", "printf '%s' " + codex.rules_option(f).split(" ", 1)[1]],
                                           capture_output=True, text=True).stdout
        self.assertEqual(out, 'developer_instructions=Say "hello".\nNever push.')

    def test_prompt_box(self):
        self.assertEqual(codex.prompt_box(IDLE), "Ask Codex to do anything")
        self.assertEqual(codex.prompt_box(TYPED), "Reply with the word pong")
        self.assertEqual(codex.prompt_box(WORKING), "Ask Codex to do anything", "it can be typed to while it works")
        self.assertIsNone(codex.prompt_box(MODEL_MENU))
        self.assertIsNone(codex.prompt_box(UPDATE))
        self.assertTrue(codex.choice_on_screen(MODEL_MENU) and codex.choice_on_screen(UPDATE))
        self.assertFalse(codex.choice_on_screen(IDLE))
        self.assertIsNone(engines.get("claude").prompt_box(IDLE), "Claude's check does not see Codex's box")

    def test_features_and_labels(self):
        self.assertEqual(codex.FEATURES, frozenset())
        self.assertEqual(codex.LABEL, "Codex")
        self.assertEqual(codex.model_label("gpt-5-codex"), "GPT-5 Codex")


class Live(unittest.TestCase):
    """Running sessions: the process table, the conversation locks and the screen are faked; the rest is real."""
    def setUp(self):
        for p in (dashboard.ACCOUNTS,):
            if p.exists():
                p.unlink()
        shutil.rmtree(CODEX_ACC, ignore_errors=True)
        (CODEX_ACC / "thread-writer-locks").mkdir(parents=True)
        write_accounts([{"id": "zz-codex", "name": "zz Codex", "engine": "codex", "home": "~/.claude-accounts/zz-codex"}])
        self.saved = (codex._codex_processes, codex._environ, codex._lsof, codex._cwds, vibe.locate, vibe.tmux)
        self.procs, self.env, self.holders, self.screens, self.panes = [], {}, [], {}, {}
        codex._codex_processes = lambda: self.procs
        codex._environ = lambda pid: self.env.get(pid, {})
        codex._lsof = lambda args: [(pid, path) for pid, path in self.holders if path in args or "cwd" in args]
        codex._cwds = lambda pids: {p: "/Users/someone/project" for p in pids}
        vibe.locate = lambda pids: {p: ("/dev/ttys001", None, self.panes.get(p, "")) for p in pids}
        real_tmux = self.saved[5]
        vibe.tmux = lambda *a: "\n".join(self.screens.get(a[3][1:-1], [])) if a[0] == "capture-pane" else real_tmux(*a)
        codex._pairs.clear()
        codex._envs.clear()
        codex._status.clear()
        self.hub = dashboard.Hub(vibe)

    def tearDown(self):
        codex._codex_processes, codex._environ, codex._lsof, codex._cwds, vibe.locate, vibe.tmux = self.saved

    def proc(self, pid, sid, title="", held_by_self=True, started=None):
        self.procs.append({"pid": pid, "start": started or time.time() - 60, "cmd": "codex --no-daemon"})
        self.env[pid] = {"CODEX_HOME": str(CODEX_ACC), "VIBE_AGENT_TITLE": title} if title else {"CODEX_HOME": str(CODEX_ACC)}
        lock = CODEX_ACC / "thread-writer-locks" / f"{sid}.lock"
        lock.touch()
        self.holders.append((pid if held_by_self else 99999, str(lock)))

    def fresh(self):
        self.hub._rows = (0.0, [])
        return self.hub.rows()

    def test_listed_with_plan_and_conversation(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        self.proc(os.getpid(), SID, "zz codex pong")
        self.panes[os.getpid()] = "zz-codex-pong"
        self.screens["zz-codex-pong"] = IDLE
        write_accounts([{"id": "zz-codex", "name": "zz Codex", "engine": "codex", "home": "~/.claude-accounts/zz-codex"}])
        rows = self.fresh()
        a = next(x for x in rows if x["engine"] == "codex")
        self.assertEqual((a["title"], a["sid"], a["plan"], a["account"], a["group"], a["label"], a["where"], a["tmux"]),
                         ("zz codex pong", SID, "zz Codex", "zz-codex", "waiting", "waiting for you", "this app", "zz-codex-pong"))
        self.assertEqual(a["cwd"], "/Users/someone/project")
        self.assertEqual(self.hub.scan(SID)["said"], "pong")
        row = self.hub.row(a)
        self.assertEqual(row["features"], [])
        self.assertIsNone(row["ask"])
        self.assertEqual(row["snippet"], "pong")
        self.assertEqual(self.hub.vitals(a)["model"], "GPT-6.2 Sol")
        self.assertEqual(self.hub.agent(a["pid"])["turns"][-1]["text"], "pong")

    def test_working_while_a_turn_is_open(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl", upto=20)      # the second turn has started, not finished
        self.proc(os.getpid(), SID, "zz w")
        a = next(x for x in self.fresh() if x["engine"] == "codex")
        self.assertEqual((a["group"], a["label"]), ("working", "working"))

    def test_a_choice_on_screen_holds_the_queue(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        self.proc(os.getpid(), SID, "zz menu")
        self.panes[os.getpid()] = "zz-menu"
        self.screens["zz-menu"] = MODEL_MENU
        a = next(x for x in self.fresh() if x["engine"] == "codex")
        self.assertEqual((a["group"], a["label"]), ("waiting", "needs an answer in its terminal"))
        self.hub.queues[SID] = [{"id": 1, "text": "next"}]
        try:
            self.hub.queue_step()
        finally:
            self.hub.queues.pop(SID, None)
        self.assertIn("prompt of its own", self.hub.qnote[SID])

    def test_new_session_before_its_first_message(self):
        """Codex writes the conversation file only with the first message; the lock names it from the start."""
        self.proc(os.getpid(), "01a22f4f-acba-7b30-942d-5fd77df0ae2e", "zz codex blank")
        a = next(x for x in self.fresh() if x["engine"] == "codex")
        self.assertEqual((a["sid"], a["title"], a["group"], a["label"]), ("01a22f4f-acba-7b30-942d-5fd77df0ae2e", "zz codex blank", "waiting", "waiting for you"))
        self.assertIsNone(self.hub.transcript_path(a["sid"]))
        self.assertEqual(self.hub.scan(a["sid"])["turns"], common.new_scan()["turns"])

    def test_started_by_hand_named_by_codex(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        self.proc(os.getpid(), SID)
        con = sqlite3.connect(CODEX_ACC / "state_5.sqlite")
        con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT NOT NULL, name TEXT)")
        con.execute("INSERT INTO threads VALUES (?, ?, ?)", (SID, "Reply with the word pong", "Reply with pong"))
        con.commit()
        con.close()
        self.panes.clear()
        a = next(x for x in self.fresh() if x["engine"] == "codex")
        self.assertEqual((a["title"], a["tmux"]), ("Reply with pong", ""))

    def test_shared_background_server_pairs_by_folder_and_time(self):
        """Codex started by hand shares one server that holds every lock: each process gets the conversation
        begun nearest after it started, in its own folder."""
        now = time.time()
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        rollout(CODEX_ACC, SID_ERR, "error-then-reply.jsonl")
        self.proc(os.getpid(), SID, held_by_self=False, started=now - 30)
        self.proc(os.getppid(), SID_ERR, held_by_self=False, started=now - 300)
        os.utime(CODEX_ACC / "thread-writer-locks" / f"{SID}.lock", (now - 29, now - 29))
        os.utime(CODEX_ACC / "thread-writer-locks" / f"{SID_ERR}.lock", (now - 299, now - 299))
        got = {x["pid"]: x["sid"] for x in self.fresh() if x["engine"] == "codex"}
        self.assertEqual(got, {os.getpid(): SID, os.getppid(): SID_ERR})

    def test_typing_checks_codex_input_box(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        self.proc(os.getpid(), SID, "zz say")
        self.panes[os.getpid()] = "zz-say"
        self.screens["zz-say"] = IDLE
        a = next(x for x in self.fresh() if x["engine"] == "codex")
        pasted, keys = [], []

        def paste(name, text):
            pasted.append((name, text))
            self.screens[name] = TYPED          # what Codex shows once the paste lands
            return True
        real_paste, real_tmux = self.hub.tmux_paste, vibe.tmux
        self.hub.tmux_paste = paste
        vibe.tmux = lambda *x: keys.append(x) or "" if x[0] == "send-keys" else real_tmux(*x)
        try:
            self.assertTrue(self.hub.type_into(a, "Reply with the word pong"))
            self.screens["zz-say"] = IDLE      # a paste that never lands is tried three times, then refused
            self.hub.tmux_paste = lambda name, text: pasted.append((name, text)) or True
            self.assertFalse(self.hub.type_into(a, "again"))
        finally:
            self.hub.tmux_paste, vibe.tmux = real_paste, real_tmux
        self.assertEqual(pasted[0], ("zz-say", "Reply with the word pong"))
        self.assertEqual(len(pasted), 4)
        self.assertEqual(keys[0][-1], "Enter")

    def test_history_leaves_out_scripted_runs(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        rollout(CODEX_ACC, SID_EXEC, "tools.jsonl", day="2026/11/18")
        self.hub.index_past()
        got = [(e["sid"], e["first"], e["plan"], e["place"]) for e in self.hub.past if e.get("account") == "zz-codex"]
        self.assertEqual(got, [(SID, "Reply with the word pong", "zz Codex", "project")])
        h = self.hub.history("pong")
        self.assertEqual([x["sid"] for x in h["shown"]], [SID])
        self.assertEqual(h["shown"][0]["via"], "Terminal")

    def test_reopen_from_history_uses_codex_resume(self):
        rollout(CODEX_ACC, SID, "interactive.jsonl")
        self.hub.index_past()
        entry = next(e for e in self.hub.past if e["sid"] == SID)
        entry["cwd"] = TMP                        # the recorded folder is a placeholder; reopen in a real one
        seen = {}
        real = self.hub.start
        self.hub.start = lambda acc, label, cwd, **how: seen.update(acc=acc["id"], cmd=engines.get(acc["engine"]).start_command(acc, label, cwd, **how)) or ""
        try:
            r = self.hub.act("resume", {"sid": SID})
        finally:
            self.hub.start = real
        self.assertNotIn("error", r, r)
        self.assertEqual(seen["acc"], "zz-codex")
        self.assertIn(f"codex resume --no-daemon -c check_for_update_on_startup=false", seen["cmd"])
        self.assertTrue(seen["cmd"].endswith(SID))
        self.assertIn(f"CODEX_HOME={CODEX_ACC}", seen["cmd"])

    def test_manager_reads_its_reply_and_answers_into_it(self):
        """The manager (on its Claude account) reads a Codex agent that stopped, asks him in its thread, and
        types his answer into the Codex agent."""
        rollout(CODEX_ACC, SID_EXEC, "tools.jsonl")
        self.proc(os.getpid(), SID_EXEC, "report writer")
        self.panes[os.getpid()] = "report-writer"
        self.screens["report-writer"] = IDLE
        a = next(x for x in self.fresh() if x["engine"] == "codex")
        self.assertTrue(self.hub.manages(a))
        key, asked, reply = self.hub.last_reply(SID_EXEC)
        self.assertEqual(asked, "Check the notes file and write a short report.")
        self.assertTrue(reply.startswith("Done. The report is at"))
        prompts, typed = [], []
        card = {"did": "It wrote the report.", "stop": "decision", "kind": "other", "finished": True, "nothing": False, "look": "",
                "needs": [{"q": "Publish it?", "options": [{"label": "Yes", "say": "Yes, publish it."}, {"label": "No", "say": "Not yet."}], "pick": 0}]}
        real_read, real_type, real_arrived = self.hub.read_run, self.hub.type_into, self.hub.arrived
        self.hub.read_run = lambda prompt, **k: prompts.append(prompt) or json.dumps(card)
        self.hub.type_into = lambda agent, text, files=(): typed.append((agent["sid"], text)) or True
        self.hub.arrived = lambda sid, size, wait=8.0: True
        try:
            self.hub.desk_card(a, key, asked, reply)
            m = next(x for x in self.hub.thread if x.get("sid") == SID_EXEC and x.get("kind") == "ask")
            self.assertEqual((m["agent"], m["state"], m["card"]["needs"][0]["q"]), ("report writer", "open", "Publish it?"))
            r = self.hub.act("thread-answer", {"id": m["id"], "text": "Yes, publish it."})
        finally:
            self.hub.read_run, self.hub.type_into, self.hub.arrived = real_read, real_type, real_arrived
        self.assertIn("Done. The report is at", prompts[0])
        self.assertNotIn("error", r, r)
        self.assertEqual(typed, [(SID_EXEC, "Yes, publish it.")])


class Accounts(unittest.TestCase):
    def setUp(self):
        if dashboard.ACCOUNTS.exists():
            dashboard.ACCOUNTS.unlink()
        shutil.rmtree(Path(TMP) / ".claude-accounts", ignore_errors=True)
        self.hub = dashboard.Hub(vibe)

    def test_add_a_codex_account_with_the_same_settings(self):
        src = Path(TMP) / ".codex"
        src.mkdir(exist_ok=True)
        (src / "config.toml").write_text('model = "x"\nmodel_provider = "amazon-bedrock"\n')
        os.chmod(src / "config.toml", 0o600)
        r = self.hub.act("account-add", {"name": "Codex Work", "engine": "codex", "copy": True})
        self.assertNotIn("error", r, r)
        self.assertIn("config.toml", r["ok"])
        home = Path(TMP) / ".claude-accounts" / "codex-work"
        self.assertEqual((home / "config.toml").read_text(), 'model = "x"\nmodel_provider = "amazon-bedrock"\n')
        self.assertEqual(os.stat(home / "config.toml").st_mode & 0o777, 0o600, "it can hold keys: still his only")
        acc = self.hub.account("codex-work")
        self.assertEqual(codex.env(acc), {"CODEX_HOME": os.path.realpath(home)})
        self.assertIn("error", self.hub.act("account-manager", {"id": "codex-work"}), "the manager stays on Claude")
        st = self.hub.state()
        self.assertIn({"name": "codex", "label": "Codex", "copy": ["config.toml", "AGENTS.md"]}, st["engines"])
        view = next(x for x in st["accounts"] if x["id"] == "codex-work")
        self.assertEqual((view["label"], view["can_manage"]), ("Codex", False))

    def test_aws_sign_in_is_read_from_the_sso_cache(self):
        aws = Path(TMP) / ".aws"
        (aws / "sso" / "cache").mkdir(parents=True, exist_ok=True)
        (aws / "config").write_text("[default]\nsso_session = acme\nregion = us-east-1\n\n[sso-session acme]\nsso_region = us-west-2\n")
        cache = aws / "sso" / "cache" / (__import__("hashlib").sha1(b"acme").hexdigest() + ".json")
        cache.write_text(json.dumps({"expiresAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))}))
        self.assertEqual(codex._aws_signin(), {"in": True, "who": "AWS (acme)", "plan": "AWS Bedrock"})
        cache.write_text(json.dumps({"expiresAt": "2026-01-01T00:00:00Z"}))
        self.assertFalse(codex._aws_signin()["in"])


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2, warnings="ignore")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
