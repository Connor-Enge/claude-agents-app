"""Tests for "what needs the user": the live question read off an agent's screen, and the one count every tab uses.
Run from the repository folder:

    python3 server/tests/test_needs.py

Nothing of the real ~/.claude or ~/.claude/vibe is read or written, no tmux session is touched and no model is run."""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
TMP = os.path.realpath(tempfile.mkdtemp(prefix="vibe-needs-test-"))
os.environ["HOME"] = TMP
os.environ["VIBE_TMUX_SOCKET"] = "vibe-unit-needs"
os.environ["VIBE_HOME"] = TMP
sys.dont_write_bytecode = True

loader = importlib.machinery.SourceFileLoader("vibe", str(REPO / "launcher/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
sys.modules["vibe"] = vibe
loader.exec_module(vibe)
sys.path.insert(0, str(REPO / "server"))
import dashboard  # noqa: E402

SCREEN = (HERE / "fixtures" / "picker-preview.txt").read_text().splitlines()


class Picker(unittest.TestCase):
    def test_a_question_with_a_preview_beside_its_options_is_read(self):
        ask = dashboard.Hub.read_picker(dashboard.Hub, SCREEN)
        self.assertIsNotNone(ask)
        self.assertEqual(ask["title"], "When you open the project hub, what should the first screen be built around?")
        self.assertEqual([o["label"] for o in ask["options"]], ["Organic pulse", "Needs-me inbox", "What it found and did", "Pipeline board"])
        self.assertEqual([t["label"] for t in ask["tabs"]], ["Home screen", "Navigation", "Work view", "First screen"])
        self.assertIn("Recommended", ask["options"][0]["about"])
        self.assertNotIn("│", " ".join(o["about"] for o in ask["options"]))

    def test_the_footer_a_few_lines_up_and_the_cursor_on_a_later_option(self):
        ask = dashboard.Hub.read_picker(dashboard.Hub, (HERE / "fixtures" / "picker-preview-2.txt").read_text().splitlines())
        self.assertIsNotNone(ask)
        self.assertTrue(ask["title"].startswith("How should the queue of opportunities"))
        self.assertEqual([o["label"] for o in ask["options"]], ["Ranked list, page beside", "Board by stage", "Grouped by focus area"])
        self.assertEqual([t["done"] for t in ask["tabs"]], [True, True, False, False])

    def test_the_lowercase_footer_of_newer_claude_code(self):
        ask = dashboard.Hub.read_picker(dashboard.Hub, (HERE / "fixtures" / "picker-lowercase-footer.txt").read_text().splitlines())
        self.assertIsNotNone(ask)
        self.assertEqual(ask["title"], "Which color?")
        self.assertEqual([o["label"] for o in ask["options"] if o["kind"] == "option"], ["Red", "Blue"])

    def test_a_plain_screen_has_no_question(self):
        self.assertIsNone(dashboard.Hub.read_picker(dashboard.Hub, ["⏺ Done. The page is at /x.", "", "❯ ", "  ? for shortcuts"]))


def hub(agents, thread=(), policy=None, screens=None, logs=None):
    """A Hub with only what "what needs the user" reads: agents, the thread, his settings, and what each agent's screen and conversation show."""
    import threading
    h = object.__new__(dashboard.Hub)
    h.lock, h.thread, h.policy, h.cards = threading.Lock(), list(thread), dict(policy or {}), {}
    h.rows = lambda: agents
    h.picker = lambda a: (screens or {}).get(a["sid"])
    h.scan = lambda sid: {"now": "Asking you a question" if (logs or {}).get(sid) else "", "ask": (logs or {}).get(sid), "said": "Done.", "origin": ""}
    h.last_reply = lambda sid: (f"{sid}:1", "", "Done.")
    h.can = lambda a, f: True
    return h


def agent(sid, title, group="waiting", age_s=600):
    return {"sid": sid, "title": title, "group": group, "age": age_s * 1000, "pid": hash(sid) % 9999}


class Needs(unittest.TestCase):
    def test_one_count_with_helpers_left_out(self):
        rows = [agent("a", "CarEdge"), agent("b", "Manager (phone)"), agent("c", "zz someone's test"), agent("d", "Deals", "working")]
        each, out = hub(rows, policy={"seen": {}}).needs_now()
        self.assertEqual(each["b"], "helper")
        self.assertEqual(each["c"], "helper")
        self.assertEqual(out["look"], ["CarEdge"])
        self.assertEqual(out["working"], 1)
        self.assertEqual(out["line"], "Nothing needs your decision · 1 finished, look when you can · 1 working")

    def test_a_question_on_its_screen_needs_him_even_with_nothing_in_the_thread(self):
        rows = [agent("a", "Project Hub")]
        screen = {"a": {"title": "What first?", "key": "k1", "options": []}}
        each, out = hub(rows, screens=screen).needs_now()
        self.assertEqual(each["a"], "decide")
        self.assertEqual(out["line"], "1 needs your decision")

    def test_a_question_only_its_conversation_file_shows_still_counts(self):
        log = {"a": {"questions": [{"question": "Which layout?", "options": [{"label": "List"}, {"label": "Board"}]}]}}
        h = hub([agent("a", "Project Hub")], logs=log)
        self.assertEqual(h.needs_now()[0]["a"], "decide")
        self.assertEqual(h.logged_ask(agent("a", "x"))["title"], "Which layout?")

    def test_muted_and_decisions_only_are_respected(self):
        rows = [agent("a", "Muted one"), agent("b", "Decisions one")]
        screen = {"a": {"title": "Q", "key": "k", "options": []}}
        each, _ = hub(rows, policy={"notify": {"Muted one": "mute", "Decisions one": "decisions"}, "seen": {}}, screens=screen).needs_now()
        self.assertEqual(each, {"a": "idle", "b": "idle"})

    def test_a_dismissed_question_stops_counting(self):
        rows = [agent("a", "Project Hub")]
        screen = {"a": {"title": "Q", "key": "k1", "options": []}}
        gone = [{"id": 1, "sid": "a", "kind": "ask", "state": "dismissed", "card": {"key": "k1"}}]
        self.assertEqual(hub(rows, thread=gone, policy={"seen": {"a": time.time()}}, screens=screen).needs_now()[0]["a"], "idle")

    def test_opening_it_clears_finished(self):
        rows = [agent("a", "CarEdge", age_s=600)]
        self.assertEqual(hub(rows, policy={"seen": {"a": time.time() - 60}}).needs_now()[0]["a"], "idle")
        self.assertEqual(hub(rows, policy={"seen": {"a": time.time() - 6000}}).needs_now()[0]["a"], "look")


if __name__ == "__main__":
    unittest.main(verbosity=1)
