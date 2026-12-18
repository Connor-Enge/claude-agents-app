"""Tests for clean titles, test-run hiding, names and the hand-over name. Run from the repository folder:

    python3 server/tests/test_names.py

Nothing of the real ~/.claude or ~/.claude/vibe is read or written, and no model is run."""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
TMP = os.path.realpath(tempfile.mkdtemp(prefix="vibe-names-test-"))
os.environ["HOME"] = TMP
os.environ["VIBE_TMUX_SOCKET"] = "vibe-unit-names"
os.environ["VIBE_HOME"] = TMP
sys.dont_write_bytecode = True

loader = importlib.machinery.SourceFileLoader("vibe", str(REPO / "launcher/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
sys.modules["vibe"] = vibe
loader.exec_module(vibe)
sys.path.insert(0, str(REPO / "server"))
import dashboard  # noqa: E402
from engines import claude  # noqa: E402


class Titles(unittest.TestCase):
    def test_pasted_wrapper_is_stripped(self):
        self.assertEqual(dashboard.clean_title('<pasted_content id="3a18"> Read the pasted Slack messages below and tell the user the 3 numbers. Do nothing else.'),
                         "Read the pasted Slack messages below and tell the user the 3 numbers.")

    def test_cut_at_a_word(self):
        t = dashboard.clean_title("word " * 40, 30)
        self.assertTrue(t.endswith("…") and not t[:-1].endswith(" ") and len(t) <= 31)
        self.assertTrue(all(w == "word" for w in t[:-1].split()))

    def test_reminders_and_manager_lead_in_go(self):
        self.assertEqual(dashboard.clean_line("<system-reminder>secret</system-reminder>" + dashboard.FROM_MANAGER + "Carry on."), "Carry on.")

    def test_unclosed_paste_tag_never_reaches_the_conversation(self):
        self.assertEqual(claude.clean_prompt('<pasted_content id="0117">\nPlease write a handoff note'), "Please write a handoff note")

    def test_test_runs(self):
        self.assertTrue(dashboard.is_test("zz w2 check", ""))
        self.assertTrue(dashboard.is_test("Anything", "/Users/x/Main Projects/scratch"))
        self.assertFalse(dashboard.is_test("ABC-4545 epic ticket", "/Users/x/Main Projects"))

    def test_next_name(self):
        self.assertEqual(dashboard.Hub.next_name("Project Hub"), "Project Hub, part 2")
        self.assertEqual(dashboard.Hub.next_name("Project Hub, part 2"), "Project Hub, part 3")


if __name__ == "__main__":
    unittest.main()
