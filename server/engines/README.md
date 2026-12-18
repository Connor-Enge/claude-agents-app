# Engines: how to add another kind of agent program

The Agents app runs and steers agent programs in terminals. An **engine** is the one module that knows how
one kind of program works: Claude Code today (`claude.py`), Codex and Gemini next. The rest of the app
(`dashboard.py`, the page, the manager) reaches anything program-specific only through the functions below.
Adding an engine means writing one module in this folder, adding one `register()` line at the bottom of
`__init__.py`, and adding the file to `tools/manifest.tsv` so the installer copies it. Nothing else changes.

An **account** is one plan the person pays for, on one engine: `{"id", "name", "engine", "home"}`, saved in
`~/.claude/vibe/accounts.json` (see `server/accounts.py`). `home` is that program's own settings folder, where
its sign-in, live sessions and conversation files live. Two accounts on the same engine are two folders.
Every function that takes `account` gets this dict with `home` already expanded to a full path.

## The functions

Required (registration fails without them):

| Function | Returns |
|---|---|
| `sessions(account)` | Every running session of this account, as a list of agent dicts (below). Called about once a second while the page is open: keep it cheap. |
| `start_command(account, label, cwd, prompt_file=None, resume=None, fork=False, extra="")` | The one shell command line, with any `VAR=value ` prefix, that starts the program. The app types it into a fresh tmux window in `cwd` (followed by `; exit`). `label` names the agent (the app later finds it by this title). `prompt_file`: a file holding the first message, to be sent as the opening instruction. `resume`: a conversation id to reopen. `fork`: reopen it as a copy with a new id (the original stays untouched). `extra`: options the app adds (working rules, an isolated copy of the repo, a model); put them where the program accepts options. |
| `transcript_path(account, sid)` | The conversation file of one session (a `Path`), or `None` if it can't be found yet. |
| `read(path, state)` | Fold whatever has changed in that file since the last call into `state` (below), and return `state`. Called often, so read incrementally: keep your position in `state["offset"]`. If the file was replaced or got shorter, call `common.reset(state)` first. `path` may be `None`. Never raise for one odd line: skip it. |
| `history(account)` | Every past conversation of this account, for the History tab: a list of `{"sid", "title", "cwd", "first", "last_prompt", "cost", "last", "size", "via", "place", "hay"}`. `last` is the file's change time (seconds), `first`/`last_prompt` the first and the latest thing the person typed, `cost` dollars or `None`, `via` the program's own word for where it ran (the page says "VS Code" if it contains `vscode`, else "Terminal"), `place` is `host.place(cwd)`, `hay` the lower-case text the search looks in. Leave out automated runs. Cache by file change time: it is called every two minutes. |
| `rules_option(path)` | The option text that adds the file at `path` to a new agent's standing instructions (Claude: `--append-system-prompt-file <path>`), or `""` if the program can't take them. |

Optional (the defaults in `__init__.py` are used when missing):

| Name | Default | What it is |
|---|---|---|
| `NAME` | (required) | The engine's id, as written in `accounts.json`. |
| `LABEL` | `NAME` capitalised | How the page names it, e.g. "Codex". |
| `FEATURES` | none | Which of the features below this program supports. |
| `env(account)` | `{}` | Environment variables that run the program under this account. Used for the start command and for any helper run. |
| `worktree_option(slug)` | `""` | Option that gives the agent its own isolated git copy, used when a second agent starts in a repo that already has one. `""`: they share the folder. |
| `helpers(path)` | none running | Helper agents (subagents) the session started: `{"running", "recent", "total", "done"}`; see `claude.helpers`. |
| `prompt_box(lines)` | `None` | Given the lines on the agent's screen (tmux capture), the text in its input box, or `None` when its input box isn't showing (a choice, a sign-in screen). The app compares it before and after a paste to tell whether the paste landed; `None` means it trusts the paste. |
| `model_label(mid)` | Claude's naming | How a model id reads in the page (`claude-fable-5-2` → "Fable 5.2", Codex: `openai.gpt-6.2-sol` → "GPT-6.2 Sol"). |
| `COPY`, `DEFAULT_HOME` | `()`, `""` | The files "Same settings as …" copies into a new account's folder, and the program's own folder they come from when it has no account yet. With `COPY` empty, Settings shows no "Same settings" switch. |
| `FIRST_AT_DEFAULT` | `False` | `True`: the first account added on this engine is `DEFAULT_HOME` itself (so it sets nothing), later ones get `~/.claude-accounts/<id>`. Gemini uses this. |
| `signed_in(account)` | `None` | `{"in": bool, "who": "email or name", "plan": "what the program calls the plan"}`, or `None` if it can't tell. It may run a subprocess: the app calls it in the background (at start, every five minutes when there are several accounts, every ten seconds while a sign-in terminal is open), never while drawing the page. |

`host` is set on every engine module by `engines.bind()`: it is the launcher (`launcher/vibe`), loaded as a module.
Useful parts: `host.locate(pids)` → `{pid: (tty device, Ghostty [id, title] or None, tmux session name or "")}`,
`host.alive(pid)`, `host.tmux(*args)`, `host.place(cwd)`, `host.clean_env()`, `host.run(cmd)`, `host.WORKSHOP`.

## FEATURES

The page and the server hide what an agent's engine does not support, per agent.

| Feature | What it means | If missing |
|---|---|---|
| `questions` | Live multiple-choice questions are read off its screen (`Hub.picker`, Claude Code's numbered list with "Esc to cancel"), shown as buttons and answered with a key press. | No buttons; the manager never posts its screen as a question. |
| `aside` | Side questions (Claude's `/btw`), answered in a panel at the foot of its screen. | "Ask on the side" is not offered and is refused. |
| `slash` | `/` commands: the suggestions menu, and the model and memory menus in the agent's header (they type `/model`, `/compact`…). | No `/` menu; model and memory show as plain text. |
| `remote` | Remote Control (`--remote-control`), used by the phone side. | Not used today outside the manager's own Claude account. |
| `cost` | Cost per session, from the program's status line (`~/.claude/vibe/status/<sid>.json`, written by `vibe _status`). | No cost shown (it is simply never found). |
| `manager` | The manager's own headless runs can use this account. | The account is not offered as "the manager runs on". |

The manager's own runs (reading each agent that stops, its replies, the watch, the phone session) are
Claude Code runs with Claude-specific options, so today only accounts on the `claude` engine can host the
manager. It manages agents on every account the same way regardless.

## The agent dict (`sessions()`)

| Key | Meaning |
|---|---|
| `pid` | The program's process id. The page and every action address an agent by it. |
| `sid` | Its conversation id: the key for `transcript_path`, the lined-up messages, the manager's notes. Unique across all accounts. `""` until known. |
| `kind` | `"interactive"` for a person-driven session. |
| `title` | Its name. A name the person or the app chose wins (the app finds the agents it started by this). |
| `group`, `label` | `"working"` / `"working"`, or `"waiting"` / `"waiting for you"` when its turn is over and it can be typed to. Any other label means "showing a prompt of its own": the queue then holds rather than type into it. |
| `age` | Milliseconds since its state last changed. |
| `cwd` | Folder it was started in. |
| `dev`, `term`, `tmux`, `where` | From `host.locate`: tty device, Ghostty terminal id, tmux session name (set when it runs in this app's terminals: then the app can type into it), and a word for where it runs ("this app", "Ghostty", "VS Code", …). |
| `bg` | Its turn is over but a background command it started is still running. |
| `bot` | A scheduled, scripted run nobody drives (left out of the list). |

The app adds `account`, `plan` (the account's name when there is more than one account, else `""`) and `engine`.

## The state dict (`read()`)

`common.new_scan()` makes it. The app reads these fields; fill the ones your program's file can tell you.

| Field | Meaning |
|---|---|
| `offset` | Your own reading position (bytes, or anything you like). |
| `turns` | The conversation so far, oldest first (a deque of the last 60). Each turn is a dict: `{"id", "role", "text", "at"}` plus, for `role` `"agent"`: `"end"` (time of its last entry), `"steps"` (tool steps taken), `"tools"` (`{group word: count}`), `"notes"` (earlier texts in the same reply), `"stopped"` (interrupted), and optionally `"events"` (below). For `role` `"you"`: `"images"` (pictures attached). `role` `"note"` is a line from the app ("the conversation was summarised here"). Times are seconds since 1970 (`common.stamp` reads ISO text). `id` is `state["seq"]` after you add one to it. |
| `cur` | The agent reply being built right now (same shape as an agent turn, with `"events"` and `"open"`), or `None`. `common.close_turn(state)` moves it into `turns`. |
| `seq` | The last turn id handed out. |
| `said` | The latest thing the agent wrote (its last text). |
| `asked`, `asked_at` | The latest thing the person typed, and when. |
| `now`, `now_at` | What it is doing this moment in plain words ("Reading deals.html"), or `""` once it has written text. `"Asking you a question"` makes the app treat it as asking. |
| `links` | `OrderedDict` url → `{"url", "kind", "at", "label"}`, newest last, at most 80 (`common.LINK`, `link_kind`, `link_label`). |
| `files` | Paths it wrote, most recent last. |
| `seen` | Pictures and pages it looked at or named (`common.see(state, path, cwd)`). |
| `pulse` | `{minute number: entries}`: the activity sparkline. |
| `origin` | What started the latest turn (`"scheduled"` for a timer: a short reply to a timer is not a stop that needs the person). |
| `ctx`, `out`, `model`, `effort` | Context tokens in use, output tokens so far, model id, effort level. |
| `steps`, `prompts`, `helpers` | Counts over the whole session. |
| `title` | The program's own title for the conversation, if it makes one. |
| `ask` | Claude-only: an `AskUserQuestion` in flight. Leave as is. |

An event in `"events"` is `{"k": "say", "text", "at"}`, `{"k": "think", "ms", "at"}`, or
`{"k": "tool", "name", "group", "what", "cmd", "at"}` plus, once its result is in, `"out"` (an excerpt),
`"more"`, `"pics"`, `"err"`, `"took"`, and `"path"` for a file it wrote. Keep at most
`common.EVENTS_PER_TURN` per reply.

## Typing into an agent

Typing does not go through the engine. Every agent the app starts runs in its own tmux window on the app's tmux
server (`tmux -L vibe`; `VIBE_TMUX_SOCKET` names another one, which is how tests stay off the live agents).
The app pastes text with `load-buffer` + `paste-buffer -p`, presses Enter, then checks the conversation file grew
(`Hub.arrived`); Esc interrupts. So an adapter only needs `sessions()` to report the `tmux` name, which
`host.locate` does for any program started this way. Programs whose prompt box is not Claude's (`❯` above a
`─` line) still get the text; only the "did the paste land" check (`Hub.prompt_box`) can't see it, and the
app then trusts the paste. An engine whose input box looks different says how to read it with `prompt_box(lines)`.

## Codex (`codex.py`)

How Codex 0.167.2 keeps its sessions, and what the adapter does with that, is written at the top of `codex.py`. In short:
the conversation is `sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl` (appended, written from the first message on);
the process that writes it holds `thread-writer-locks/<id>.lock`, which pairs a running Codex with its conversation
(exactly for agents the app starts, because it starts them with `--no-daemon`; by folder and start time for a Codex
started by hand that shares Codex's background server). A turn is in progress between `task_started` and
`task_complete`/`turn_aborted`. The name the app gave an agent travels in its environment (`VIBE_AGENT_TITLE`).
Working rules go in as `-c developer_instructions="$(cat <file>)"`. Tests: `python3 server/tests/test_codex.py`.

## Gemini (`gemini.py`)

How Gemini CLI 0.71.1 keeps its sessions, with sources, is in `docs/gemini.md` and at the top of `gemini.py`. In short:
the conversation is `.gemini/tmp/<folder short name>/chats/session-<time>-<id start>.jsonl`, where a message written
again under the same `id` replaces the earlier one, and `$set`, `$patch` and `$rewindTo` lines change the header and
edit or drop messages; `read()` folds them the way Gemini does and rebuilds the turns. Gemini writes no file per live
session: `sessions()` finds the `gemini` process, its account (`GEMINI_CLI_HOME` in its environment) and its id (the
app starts it with `--session-id`, or `--resume`). Working or waiting comes from the terminal title Gemini sets
(`✦`, `✋`, `◇`), else from the file; its sign-in and "trust this folder?" screens are read off the screen. The name
travels in `CLI_TITLE` and `VIBE_TITLE`. No working rules (`rules_option` is `""`). Tests: `python3 server/tests/test_gemini.py`.

## Testing an adapter without a live account

`server/tests/fake_engine.py` is a complete small engine and `server/tests/test_accounts.py` shows how to test one:
make a throwaway home folder, set `HOME` and `VIBE_TMUX_SOCKET` before importing anything, write recorded (or
made-up) session and conversation files into an account folder, register the engine, add the account to
`accounts.json`, and check `Hub.rows()`, `Hub.scan(sid)`, `Hub.index_past()` and the start command. Use the
alive process ids `os.getpid()` and `os.getppid()` for "running" sessions. Run:

    python3 server/tests/test_accounts.py

Record real files once from a throwaway session on a real account (a few short turns), strip anything private,
and keep them under `server/tests/fixtures/`. Watch for the details the Claude reader depends on: it skips
lines starting `{"type":"a` (Claude's request copies) and matches `"type":"user"` without spaces, so a fixture
written by `json.dumps` with its default spacing reads differently from the real file.

## Things to know before writing codex.py or gemini.py

- **Finding sessions.** Claude Code writes `sessions/<pid>.json` per live session. Programs that don't will need
  `sessions()` to find their processes another way, for example the tmux windows this app started
  (`host.tmux("list-panes", "-a", "-F", "#{pane_pid}\t#{session_name}")`, then the program's process under each
  pane) and match each to its newest conversation file by folder and start time.
- **The conversation id.** Everything is keyed by `sid`, so it must not change during a session and must not
  collide with another account's. If the program has none, use the conversation file's name.
- **Whole-file rewrites.** A program that rewrites its conversation file each turn (instead of appending) should
  re-read it whole and rebuild `turns` when it changes (`common.reset(state)`, then fill), and keep the file's
  size or change time in `offset`. The app's "did my message arrive" check only needs the file to change.
- **Sign-in.** "Sign in" starts an ordinary agent titled "Sign in: <account>" with the account's `start_command`,
  so the program's own sign-in screen shows in the app's terminal. Until the program reports a session, the app
  shows that terminal anyway (a row with `signin: true`), so typing works before any session exists.
- **Never pass the program's default folder as a variable** if the program treats "set to the default" differently
  from "not set": Claude Code does (with `CLAUDE_CONFIG_DIR=~/.claude` it looks for `.claude.json` inside that
  folder and reports itself signed out). `claude.env()` therefore returns `{}` for `~/.claude`.
- **Status line, cost, model.** The header's cost, memory and model come from `~/.claude/vibe/status/<sid>.json`,
  which Claude Code's status line writes through `vibe _status`. Another program can write the same file
  (`cost.total_cost_usd`, `context_window.used_percentage`, `model.display_name`) and declare `cost`; otherwise leave
  `cost` out and the page shows none.
- **The manager.** It reads every agent's replies from `state` and answers by typing, so it works on any engine
  as soon as `read()` fills `turns`, `said` and `asked`. Its own runs stay on a Claude account.
