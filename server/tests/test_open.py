"""The stand-in for the Mac's "open" command (launcher/open). While the Agents window is in front, what an agent opens
still opens at once, and if the app it opens in pulls itself forward the Agents window is brought straight back.
At any other time the command is unchanged. Nothing is really opened by these tests: the app in front is pretended,
and what would run is only recorded."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPEN = str(ROOT / "launcher/open")
AGENTS = '"CFBundleIdentifier"="com.agentsapp.agents"'
CHROME = '"CFBundleIdentifier"="com.google.Chrome"'
SLACK = '"CFBundleIdentifier"="com.tinyspeck.slackmacgap"'
URL = "http://127.0.0.1:4321/"
BACK = ["/usr/bin/open", "-b", "com.agentsapp.agents"]


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists("/usr/bin/open"), "the stand-in only changes anything on a Mac")
class OpenKeepsTheKeyboard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()
        self.log, self.front = self.dir / "ran.log", self.dir / "front"
        self.in_front(AGENTS)

    def tearDown(self):
        self.in_front(AGENTS)
        time.sleep(1.6)                 # any watcher still running finishes before its folder goes
        self.tmp.cleanup()

    def in_front(self, app):
        self.front.write_text(app)

    def env(self, **more):
        return {"PATH": "/usr/bin:/bin", "HOME": str(self.dir), "AGENTS_OPEN_TEST": str(self.front), "AGENTS_OPEN_TEST_LOG": str(self.log), **more}

    def run_open(self, *args, **more):
        return subprocess.run([OPEN, *args], capture_output=True, text=True, timeout=10, env=self.env(**more), cwd=str(self.dir))

    def ran(self):
        return [line.split("\t") for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def wait(self, done, seconds=4):
        end = time.time() + seconds
        while time.time() < end and not done():
            time.sleep(0.02)
        return done()

    # ---- while the Agents window is in front
    def test_it_opens_at_once(self):
        out = self.run_open(URL)
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))
        self.assertEqual(self.ran(), [["/usr/bin/open", "-g", URL]])

    def test_the_keyboard_comes_straight_back_when_the_browser_pulls_itself_forward(self):
        self.run_open(URL)
        time.sleep(0.25)                # Chrome takes about this long to come forward
        self.in_front(CHROME)
        self.assertTrue(self.wait(lambda: BACK in self.ran(), 1), self.ran())
        self.in_front(AGENTS)           # the hand-back worked
        time.sleep(1.2)
        self.assertEqual(self.ran(), [["/usr/bin/open", "-g", URL], BACK], "handed back once, and nothing more")

    def test_a_second_grab_is_handed_back_too_then_it_stops(self):
        self.run_open(URL)
        self.in_front(CHROME)           # and it stays in front whatever is done
        time.sleep(2)
        self.assertEqual(self.ran(), [["/usr/bin/open", "-g", URL], BACK, BACK])

    def test_nothing_is_touched_when_nothing_takes_the_front(self):
        self.run_open("shot.png")
        time.sleep(1.8)
        self.assertEqual(self.ran(), [["/usr/bin/open", "-g", "shot.png"]])

    def test_him_clicking_over_to_look_a_little_later_is_left_alone(self):
        self.run_open(URL)
        time.sleep(1.8)
        self.in_front(CHROME)
        time.sleep(0.6)
        self.assertEqual(self.ran(), [["/usr/bin/open", "-g", URL]])

    def test_every_word_is_passed_on_as_given(self):
        args = ["-a", "Google Chrome", "/tmp/a file with spaces.html", "--args", "--new-window"]
        self.run_open(*args)
        self.assertEqual(self.ran(), [["/usr/bin/open", "-g", *args]])

    def test_asking_for_the_front_wins(self):
        self.run_open(URL, AGENTS_OPEN_FRONT="1")
        self.in_front(CHROME)
        time.sleep(0.6)
        self.assertEqual(self.ran(), [["/usr/bin/open", URL]])

    def test_what_the_app_opens_for_him_is_left_alone(self):
        launcher = self.dir / ".local/bin/vibe"            # the app's own launcher is the one asking: his click
        launcher.parent.mkdir(parents=True)
        launcher.write_text(f'#!/bin/bash\n"{OPEN}" "$@"\nexit $?\n')
        launcher.chmod(0o755)
        subprocess.run([str(launcher), URL], capture_output=True, text=True, timeout=10, env=self.env(), cwd=str(self.dir))
        self.in_front(CHROME)
        time.sleep(0.6)
        self.assertEqual(self.ran(), [["/usr/bin/open", URL]])

    # ---- while any other window is in front: the Mac's own command, unchanged
    def test_another_app_in_front_is_unchanged(self):
        for app in (CHROME, SLACK):
            self.in_front(app)
            for args in ([URL], ["shot.png"], ["-a", "Google Chrome", "/tmp/a file with spaces.html", "--args", "--new-window"]):
                self.run_open(*args)
                self.assertEqual(self.ran()[-1], ["/usr/bin/open", *args])
        time.sleep(0.6)
        self.assertNotIn(BACK, self.ran())

    def test_the_app_itself_uses_the_macs_own_command(self):
        for name in ("server/dashboard.py", "launcher/vibe"):
            self.assertNotIn('["open"', (ROOT / name).read_text(), name + " should open things for him with MAC_OPEN, so they come to the front")


if __name__ == "__main__":
    unittest.main()
