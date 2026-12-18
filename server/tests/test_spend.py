"""Tests for the spend tally (server/spend.py). Run from the repository folder:

    python3 server/tests/test_spend.py

Everything happens in a throwaway folder with conversation files written here, with known token counts."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.dont_write_bytecode = True
import spend  # noqa: E402

# 10:00 in the morning, local time, on a fixed day
DAY = time.mktime((2026, 11, 30, 0, 0, 0, 0, 0, -1))
NOW = DAY + 10 * 3600


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def reply(mid, at, model="claude-opus-5-5", inp=0, out=0, read=0, w1h=0, w5m=0, **more):
    u = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read, "cache_creation_input_tokens": w1h + w5m,
         "cache_creation": {"ephemeral_1h_input_tokens": w1h, "ephemeral_5m_input_tokens": w5m}, "inference_geo": "global",
         "speed": "standard", "iterations": [{"input_tokens": inp, "output_tokens": out}]}
    u.update(more)
    return {"type": "assistant", "timestamp": iso(at), "entrypoint": "cli", "cwd": "/tmp/somewhere",
            "message": {"id": mid, "model": model, "role": "assistant", "content": [{"type": "text", "text": "ok"}], "usage": u}}


def write(path, entries, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        for e in entries:
            f.write(json.dumps(e, separators=(",", ":")) + "\n")   # as Claude Code writes it


class Prices(unittest.TestCase):
    def test_known_tokens_known_dollars(self):
        # Opus 5.5: $4 in, $20 out, cache reads 0.05x, 1-hour writes 2x, 5-minute writes 1.25x
        u = reply("m", NOW, inp=1000, out=2000, read=100_000, w1h=10_000, w5m=4000)["message"]["usage"]
        want = (1000 * 4 + 2000 * 20 + 100_000 * 4 * 0.05 + 10_000 * 4 * 2 + 4000 * 4 * 1.25) / 1e6      # $0.164
        self.assertAlmostEqual(spend.price("claude-opus-5-5", u), want, places=9)
        self.assertAlmostEqual(want, 0.164, places=9)

    def test_each_model_and_modifier(self):
        u = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
        self.assertAlmostEqual(spend.price("claude-fable-5-2", u), 48)
        self.assertAlmostEqual(spend.price("claude-sonnet-5-5", u), 12)
        self.assertAlmostEqual(spend.price("claude-haiku-5-5", {"input_tokens": 1000, "output_tokens": 1000}), (0.1 + 0.5) / 1000)
        self.assertAlmostEqual(spend.price("claude-haiku-5-5", u), 3.0)              # a prompt over 100,000 tokens pays the higher price
        self.assertAlmostEqual(spend.price("claude-opus-5-5", dict(u, speed="fast")), 48)
        self.assertAlmostEqual(spend.price("claude-opus-5-5", dict(u, inference_geo="us")), 26.4)
        self.assertAlmostEqual(spend.price("claude-opus-5-5[1m]", u), 24)
        self.assertAlmostEqual(spend.price("claude-sonnet-4-5-20250929", u), 18)
        self.assertIsNone(spend.price("claude-opus-9-9", u))                         # never priced as something it is not
        self.assertIsNone(spend.price("openai.gpt-6.2", u))


class Tally(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vibe-spend-test-")
        self.home = os.path.join(self.tmp, "claude")
        self.proj = os.path.join(self.home, "projects", "-Users-x")
        self.acc = [{"id": "default", "engine": "claude", "home": self.home}]
        self.t = spend.Tally(clock=lambda: NOW)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def total(self, key="today"):
        return sum(s[key] for s in self.t.sessions().values())

    def test_one_reply_counted_once_with_its_last_line(self):
        main = os.path.join(self.proj, "s1.jsonl")
        write(main, [reply("a", NOW - 600, out=1000), reply("a", NOW - 600, out=1000), reply("a", NOW - 600, out=1000)])
        self.t.scan(self.acc)
        self.assertAlmostEqual(self.total(), 1000 * 20 / 1e6)

    def test_helper_transcript_included_under_its_agent_with_full_usage(self):
        write(os.path.join(self.proj, "s1.jsonl"), [reply("a", NOW - 600, out=1000)])
        helper = os.path.join(self.proj, "s1", "subagents", "agent-abc.jsonl")
        # a helper's first line holds partial usage, its last line the billed usage
        write(helper, [reply("h", NOW - 300, model="claude-sonnet-5-5", out=5), reply("h", NOW - 300, model="claude-sonnet-5-5", out=4000)])
        self.t.scan(self.acc)
        s = self.t.sessions()
        self.assertEqual(list(s), [("default", "s1")])
        self.assertAlmostEqual(s[("default", "s1")]["today"], 1000 * 20 / 1e6 + 4000 * 10 / 1e6)
        self.assertAlmostEqual(s[("default", "s1")]["helpers_today"], 4000 * 10 / 1e6)

    def test_midnight_boundary(self):
        write(os.path.join(self.proj, "s1.jsonl"), [reply("late", DAY - 1, out=1_000_000), reply("early", DAY + 1, out=100_000)])
        self.t.scan(self.acc)
        self.assertAlmostEqual(self.total("today"), 2.0)          # only the reply after midnight
        self.assertAlmostEqual(self.total("week"), 22.0)           # both are inside the 7 days

    def test_hour_and_rate_windows(self):
        write(os.path.join(self.proj, "s1.jsonl"), [reply("a", NOW - 2 * 3600, out=100_000), reply("b", NOW - 40 * 60, out=100_000),
                                                    reply("c", NOW - 10 * 60, out=100_000)])
        self.t.scan(self.acc)
        s = self.t.sessions()[("default", "s1")]
        self.assertAlmostEqual(s["hour"], 4.0)
        self.assertAlmostEqual(s["rate"], 2.0)
        self.assertAlmostEqual(spend.per_hour(s), 4.0)            # the last 30 minutes, doubled

    def test_incremental_and_a_half_written_line(self):
        main = os.path.join(self.proj, "s1.jsonl")
        write(main, [reply("a", NOW - 600, out=1000)])
        self.t.scan(self.acc)
        with open(main, "a") as f:
            f.write(json.dumps(reply("b", NOW - 60, out=2000), separators=(",", ":"))[:50])         # still being written
        self.t.scan(self.acc)
        self.assertAlmostEqual(self.total(), 0.02)
        with open(main, "a") as f:
            f.write(json.dumps(reply("b", NOW - 60, out=2000), separators=(",", ":"))[50:] + "\n")
        self.t.scan(self.acc)
        self.assertAlmostEqual(self.total(), 0.06)

    def test_a_copied_conversation_is_not_counted_twice(self):
        write(os.path.join(self.proj, "s1.jsonl"), [reply("a", NOW - 600, out=1000)])
        write(os.path.join(self.proj, "s2.jsonl"), [reply("a", NOW - 600, out=1000), reply("b", NOW - 60, out=1000)])
        self.t.scan(self.acc)
        self.assertAlmostEqual(self.total(), 0.04)

    def test_long_file_entered_by_time(self):
        main = os.path.join(self.proj, "big.jsonl")
        filler = {"type": "user", "timestamp": iso(NOW - 30 * 86400), "message": {"content": "x" * 3000}}
        write(main, [filler] * 2500 + [reply("old", NOW - 20 * 86400, out=1_000_000), reply("new", NOW - 60, out=1000)])
        self.assertGreater(os.path.getsize(main), 4 * 1024 * 1024)
        self.t.scan(self.acc)
        self.assertAlmostEqual(self.total("week"), 0.02)
        self.assertGreater(self.t.files[main].offset, 0)

    def test_codex_counts_tokens_not_dollars(self):
        home = os.path.join(self.tmp, "codex")
        p = os.path.join(home, "sessions", "2026", "11", "30", "rollout-2026-11-30T09-00-00-0199aaaa-bbbb-cccc-dddd-eeeeffff0000.jsonl")
        tc = lambda at, total, last: {"timestamp": iso(at), "type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"total_tokens": total}, "last_token_usage": {"total_tokens": last}}}}
        write(p, [tc(NOW - 900, 1000, 1000), tc(NOW - 900, 1000, 1000), tc(NOW - 600, 3500, 2500)])
        t = spend.Tally(clock=lambda: NOW)
        t.scan([{"id": "cx", "engine": "codex", "home": home}])
        s = t.sessions()[("cx", "0199aaaa-bbbb-cccc-dddd-eeeeffff0000")]
        self.assertEqual(s["tok_today"], 3500)
        self.assertEqual(s["today"], 0)
        self.assertEqual(s["unpriced"], 3500)
        view = spend.summarize(t.sessions(), lambda k, st: {"title": "x", "sid": k[1]}, [{"id": "cx", "name": "Codex", "engine": "codex", "agents": 1}], now=NOW)
        self.assertIsNone(view["plans"][0]["today"])             # no list price here: never a made-up dollar figure
        self.assertEqual(view["plans"][0]["tok_today"], 3500)

    def test_manager_reads_with_no_file(self):
        self.t.add("default", "manager", 0.25, at=NOW - 60)
        self.assertAlmostEqual(self.t.sessions()[("default", "manager")]["today"], 0.25)


class Alerts(unittest.TestCase):
    def view(self, today, per_hour, agents=()):
        rows = [dict({"title": "A", "sid": "s1", "hour": 0, "today": 0, "per_hour": 0, "helpers": 0}, **a) for a in agents]
        return {"today": today, "per_hour": per_hour, "top": rows[:3], "agents": rows}

    def test_pace_then_over_each_once(self):
        told, cfg = set(), {"limit": 300, "warn": True, "hot": 100}
        got = spend.check(self.view(100, 50), cfg, told, now=NOW)        # 10 am, $50/h: $300 by 2 pm
        self.assertEqual([a["level"] for a in got], ["pace"])
        self.assertIn("2:00 pm", got[0]["text"])
        self.assertEqual(spend.check(self.view(150, 50), cfg, told, now=NOW + 600), [])
        got = spend.check(self.view(310, 50), cfg, told, now=NOW + 7200)
        self.assertEqual([a["level"] for a in got], ["over"])
        self.assertEqual(spend.check(self.view(400, 50), cfg, told, now=NOW + 9000), [])

    def test_no_limit_no_day_alerts(self):
        self.assertEqual(spend.check(self.view(5000, 900), {"limit": None, "warn": True, "hot": None}, set(), now=NOW), [])

    def test_slow_pace_does_not_warn(self):
        self.assertEqual(spend.check(self.view(10, 1), {"limit": 300, "warn": True, "hot": None}, set(), now=NOW), [])

    def test_hot_agent_once_then_again_after_cooling(self):
        told, cfg = set(), {"limit": None, "hot": 100}
        hot = self.view(0, 0, [{"hour": 140, "today": 300, "per_hour": 160, "helpers": 90}])
        got = spend.check(hot, cfg, told, now=NOW)
        self.assertEqual(len(got), 1)
        self.assertIn("A spent $140 in the last hour", got[0]["text"])
        self.assertEqual(spend.check(hot, cfg, told, now=NOW + 60), [])
        spend.check(self.view(0, 0, [{"hour": 30}]), cfg, told, now=NOW + 4000)      # cooled down below half
        self.assertEqual(len(spend.check(hot, cfg, told, now=NOW + 8000)), 1)

    def test_test_copy_only_its_own_agents(self):
        hot = self.view(0, 0, [{"title": "Real agent", "hour": 500}, {"title": "zz w4 test", "sid": "s2", "hour": 500}])
        got = spend.check(hot, {"hot": 100}, set(), now=NOW, only="zz w4")
        self.assertEqual([a["sids"] for a in got], [["s2"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
