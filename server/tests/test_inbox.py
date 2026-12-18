"""Slack messages come into the Manager tab word for word, and drafts are cut from an agent's own reply.
Run: python3 server/tests/test_inbox.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import inbox      # noqa: E402

ME = "U0TEST0ME"
SEARCH = json.dumps({"results": """# Search Results for: to:<@U0TEST0ME>

## Messages (3 results)
### Result 1 of 3
Channel: DM (ID: D0AAA111)
Participants: Dana Example (ID: U0DANA), the user (ID: U0TEST0ME)
From: Dana Example <dana@example.com> (ID: U0DANA)
Time: 2026-12-01 10:52:52 EST
Message_ts: 1796140372.277209
Permalink: [link](https://acme.slack.com/archives/D0AAA111/p1796140372277209)
Text:
> Hey <@U0TEST0ME|the user>, the score swings from about $0.9M to $2.7M &amp; I&#39;d rather use yours.
>
> • Fees: doc fee only? See <https://acme.atlassian.net/browse/DO-1|the ticket>

---

### Result 2 of 3
Channel: DM (ID: D0BBB222)
From: SpaceBot (ID: U7BOT)  [BOT]
Time: 2026-11-30 20:00:35 EST
Message_ts: 1796086835.421949
Permalink: [link](https://acme.slack.com/archives/D0BBB222/p1796086835421949)
Text:
> Pod auto-updated

---

### Result 3 of 3
Channel: #true (ID: C0CCC333)
From: Steve Example <s@example.com> (ID: U0STEVE)
Time: 2026-11-24 19:21:47 EST
Message_ts: 1795566107.154339
Permalink: [link](https://acme.slack.com/archives/C0CCC333/p1795566107154339?thread_ts=1795479227.841249&cid=C0CCC333)
Text:
> <@U0TEST0ME|the user> per chat today, few key needs

---

"""})


def test_search_results():
    got = inbox.results(SEARCH)
    assert [m["sender"] for m in got] == ["Dana Example", "SpaceBot", "Steve Example"], got
    dana, bot, steve = got
    assert dana["key"] == "D0AAA111:1796140372.277209" and dana["kind"] == "dm" and dana["where"] == "a direct message"
    assert dana["link"] == "https://acme.slack.com/archives/D0AAA111/p1796140372277209"
    assert dana["raw"].splitlines()[1] == "" and "• Fees" in dana["raw"], dana["raw"]        # blank lines and bullets kept
    shown = inbox.readable(dana["raw"])
    assert shown.startswith("Hey @the user, the score swings from about $0.9M to $2.7M & I'd rather use yours."), shown
    assert "the ticket (https://acme.atlassian.net/browse/DO-1)" in shown
    assert bot["bot"] and inbox.keep_out(bot, ME) == "a bot"
    assert steve["thread_ts"] == "1795479227.841249" and steve["where"] == "#true"
    assert inbox.keep_out(dana, ME) == "" and inbox.keep_out(dict(dana, sender_id=ME), ME) == "his own"
    assert inbox.keep_out(dict(dana, raw="<!channel> lunch is here"), ME) == "an announcement to everyone"
    assert inbox.keep_out(dict(dana, at=1780000000.0), ME) == "before June 2026"


def test_second_read_and_parent():
    again = json.dumps({"messages": "Channel: DM (D0AAA111)\n\n=== Message from Dana Example (U0DANA) ===\nMessage TS: 1796140372.277209\n"
                                    "> Hey <@U0TEST0ME|the user>, the score swings from about $0.9M to $2.7M &amp; I&#39;d rather use yours.\n"
                                    "> • Fees: doc fee only? See <https://acme.atlassian.net/browse/DO-1|the ticket>\n"})
    dana = inbox.results(SEARCH)[0]
    assert inbox.flat(dana["raw"]) in inbox.flat(inbox.payload(again))       # the same words, read twice by different calls
    assert inbox.flat(dana["raw"] + " extra") not in inbox.flat(inbox.payload(again))
    thread = json.dumps({"messages": "=== THREAD PARENT MESSAGE ===\nFrom: Jason Example <j@example.com> (U0JASON)\nTime: x\nMessage TS: 1795479227.841249\n"
                                     "> First line of the parent\n> second line\n> Reactions: fire (5)\n> Files: a.zip (ID: F1)\n\n=== THREAD REPLIES (1 total) ===\n"})
    assert inbox.parent_of(thread) == ("Jason Example", "First line of the parent\nsecond line")
    assert inbox.micro("1796140372.277209", -1) == "1796140372.277208" and inbox.micro("1796140372.999999", 1) == "1796140373.000000"
    prompt, calls = inbox.fetch_prompt(inbox.results(SEARCH))
    assert calls[0][0] == "slack_read_channel" and calls[2][0] == "slack_read_thread" and calls[2][1]["message_ts"] == "1795479227.841249"


def test_the_run_can_only_read():
    cmd = inbox.command("claude", "haiku", "p", ["claude.ai Slack", "claude.ai Gmail", "github", "claude.ai Datadog (2)"])
    deny = cmd[cmd.index("--disallowedTools") + 1:]
    allow = cmd[cmd.index("--allowedTools") + 1:cmd.index("--disallowedTools")]
    for t in inbox.WRITE_TOOLS:
        assert inbox.SLACK + t in deny and inbox.SLACK + t not in allow
    assert "mcp__claude_ai_Gmail" in deny and "mcp__github" in deny and "mcp__claude_ai_Datadog_2" in deny and "mcp__claude_ai_Slack" not in deny
    assert all(a.startswith(inbox.SLACK) and a[len(inbox.SLACK):] in inbox.READ_TOOLS for a in allow)
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk" and cmd[cmd.index("--tools") + 1] == ""


REPLY = """Here is a reply you could send Dana:

> Hi Dana, thanks for running this. The mapping is a peer percentile per part,
> with the median dealer at 75. Fees are the doc fee only, for now.
>
> Happy to walk through it tomorrow.

Want me to make it shorter?"""


def test_cut_drafts():
    text, exact = inbox.cut(REPLY, "Hi Dana, thanks for running this. The mapping", "Happy to walk through it tomorrow")
    assert exact and text == "Hi Dana, thanks for running this. The mapping is a peer percentile per part,\nwith the median dealer at 75. Fees are the doc fee only, for now.\n\nHappy to walk through it tomorrow.", repr(text)
    text, exact = inbox.cut(REPLY, "“Hi Dana,  thanks for running this", "walk through it tomorrow.”")        # curly quotes and doubled spaces in the anchors
    assert exact and text.endswith("tomorrow."), text
    text, exact = inbox.cut(REPLY, "Hello Dana, I have the numbers", "Happy to walk through it tomorrow")      # words the reply does not have
    assert not exact and text == REPLY.strip()
    quoted = 'Draft for Jo:\n\n"Thanks Jo, I will look at it today and get back to you."\n\nOk?'
    assert inbox.cut(quoted, "Thanks Jo, I will look at it", "get back to you.") == ("Thanks Jo, I will look at it today and get back to you.", True)
    assert inbox.place("PR") == "github" and inbox.place("Slack") == "slack" and inbox.place("fax") == "other"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
