"""Tests for passing the user's words on in full. Run from the repository folder:

    python3 server/tests/test_carry.py

What he says to the manager is attached word for word to whatever the manager sends an agent about it.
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
TMP = os.path.realpath(tempfile.mkdtemp(prefix="vibe-carry-test-"))
os.environ["HOME"] = TMP
os.environ["VIBE_TMUX_SOCKET"] = "vibe-unit-carry"
os.environ["VIBE_HOME"] = TMP
sys.dont_write_bytecode = True

loader = importlib.machinery.SourceFileLoader("vibe", str(REPO / "launcher/vibe"))
vibe = importlib.util.module_from_spec(importlib.util.spec_from_loader("vibe", loader))
sys.modules["vibe"] = vibe
loader.exec_module(vibe)
sys.path.insert(0, str(REPO / "server"))
import dashboard  # noqa: E402

SLACK = """this is around the caredge session:

Jeremy Sherette  [7:52 AM]
Hey @alex, I ran True Score on our 7,663 active dealers.

Fees: doc fee only, or doc fee plus the other dealer fees?
Verified sales bonus: 25 sales over what window?"""


class Carry(unittest.TestCase):
    def test_his_message_goes_whole_under_the_managers_line(self):
        out = dashboard.carry("Draft a reply to this for him to review.", [(SLACK, "/x/1.txt")])
        self.assertTrue(out.startswith("Draft a reply to this for him to review."))
        self.assertIn(SLACK, out)                      # every character, line breaks included
        self.assertIn("word for word", out)

    def test_not_repeated_when_the_manager_already_included_it(self):
        line = "He says: " + SLACK.replace("\n", " ")
        self.assertEqual(dashboard.carry(line, [(SLACK, "/x/1.txt")]), line)

    def test_a_summary_does_not_count_as_including_it(self):
        out = dashboard.carry("Jeremy asks five questions about fees, perks and the 25-sales window.", [(SLACK, "/x/1.txt")])
        self.assertIn(SLACK, out)

    def test_an_earlier_message_is_carried_too(self):
        out = dashboard.carry("Do this.", [("send that to the agent", ""), (SLACK, "/x/1.txt")])
        self.assertIn("send that to the agent", out)
        self.assertIn(SLACK, out)

    def test_a_very_long_message_is_named_as_a_file_to_read_whole(self):
        long = "line of a long thread\n" * 2000
        out = dashboard.carry("Read this.", [(long, "/x/2.txt")])
        self.assertIn("/x/2.txt", out)
        self.assertIn("read every line", out)
        self.assertLess(len(out), 2000)

    def test_nothing_to_carry_leaves_the_line_alone(self):
        self.assertEqual(dashboard.carry("  Go ahead.  ", []), "Go ahead.")
        self.assertEqual(dashboard.carry("Go ahead.", [("", "")]), "Go ahead.")


if __name__ == "__main__":
    unittest.main(verbosity=1)
