# Gemini accounts in the Agents app

**Not yet proven with a real Google account.** Nobody has signed in to Gemini on this Mac, so no real conversation
with Google's model has run through the app. Everything below was checked against Gemini CLI 0.71.1 itself
(installed in a scratch folder, never globally), its documentation and its source, and run end to end in a
throwaway copy of the app with a stand-in model on this Mac (a made-up key and `GOOGLE_GEMINI_BASE_URL` pointing at
127.0.0.1, so nothing reached Google). The first real run is the checklist at the end.

## What works, and how it was checked

| What | How it was checked |
|---|---|
| Adding a Gemini account (Settings, Accounts, choose "Gemini") | Throwaway app: the first went to `~/.gemini` with nothing set, the second to `~/.claude-accounts/google-work` with `GEMINI_CLI_HOME`. |
| Sign in | Throwaway app: "Sign in" opened Gemini in the app's terminal; it was listed at once with its plan name, labelled "asking whether to trust this folder", then "showing its sign-in screen" after the app typed `1` into it. |
| Starting an agent, listing it, working or waiting | Throwaway app: listed with its name, plan and conversation; "working" while the model answered, "waiting for you" after, "needs an answer in its terminal" while Gemini asked to approve a file write. |
| Typing, and "did it arrive" | Throwaway app: messages sent from the app arrived (multi-line too); a lined-up message waited through the approval and went out after it. |
| Reading the conversation | Unit tests on real Gemini files, plus the throwaway app: his messages, replies, steps (commands, file writes), files written, links, the title. |
| History and reopening | Throwaway app: a closed agent showed in History and reopened in its own folder with its whole conversation. |
| Manager | Throwaway app with a stand-in for the manager's model: it read the Gemini agent's reply, put a question in the Manager thread, and the answer picked there was typed into the Gemini agent. |

Not available for Gemini agents (the page hides them): live multiple-choice buttons, side questions, Claude's `/`
menus (model and memory menus), Remote Control, cost per agent. The manager itself still runs on a Claude account.
The app's working rules are not given to Gemini agents (see "Working rules" below).

## How Gemini keeps things

One account is one folder. Gemini keeps its sign-in, settings and conversations in a `.gemini` folder inside its
"home"; `GEMINI_CLI_HOME` chooses that home ([configuration reference][conf], "GEMINI_CLI_HOME"; [enterprise guide][ent],
"User isolation in shared environments"; source `packages/core/src/utils/paths.ts`, `homedir()`). So `~/.gemini`
sets nothing, and an account in `~/.claude-accounts/work` runs with `GEMINI_CLI_HOME=~/.claude-accounts/work` and
keeps its files in `~/.claude-accounts/work/.gemini`. A Google sign-in is saved in that folder's `oauth_creds.json`
(source `packages/core/src/config/storage.ts`, `getOAuthCredsPath`), so two accounts don't share it. Two exceptions
share one entry in the Mac's keychain across all accounts: an API key typed into Gemini's own sign-in screen
(service `gemini-cli-api-key`), and a Google sign-in when `GEMINI_FORCE_ENCRYPTED_FILE_STORAGE=true` is set
(service `gemini-cli-oauth`, source `packages/core/src/code_assist/oauth-credential-storage.ts`). Use Google sign-in,
or an API key in an environment variable, for accounts that must stay apart.

Conversations: `.gemini/tmp/<short name>/chats/session-<UTC date and minute>-<first 8 characters of the id>.jsonl`,
one short name per working folder (`.gemini/projects.json`; the folder's path is in `tmp/<short name>/.project_root`)
([session management][sess], "Automatic saving"; source `packages/core/src/config/storage.ts` and
`packages/core/src/config/projectRegistry.ts`). Each line is JSON: the first is the header (`sessionId`, `projectHash`,
`startTime`, `lastUpdated`, `kind`); then messages (`id`, `timestamp`, `type` user / gemini / info / error / warning,
`content`, and for replies `toolCalls`, `tokens`, `model`, `thoughts`). Gemini writes a message again under the same
`id` as it changes (a reply streaming, a tool call finishing), and adds `{"$set": …}` (header changes; the title is
`summary`), `{"$patch": …}` (edits and removals: a request you stop with Esc is removed again) and `{"$rewindTo": id}`
(source `packages/core/src/services/chatRecordingService.ts`, `createJsonlRecordAccumulator`, `appendRecord`).
Older versions wrote one `.json` file and rewrote it every turn; the app reads both. Gemini deletes conversations
older than 30 days unless `general.sessionRetention` says otherwise ([configuration reference][conf]).

## How running agents are found

Gemini writes no file per running session. The app looks for Gemini's own process (`node …/gemini`, keeping the
first of the two processes it runs as), reads its account from `GEMINI_CLI_HOME` in the process's environment, its
folder from the process, and its conversation from its command line: the app always starts Gemini with
`--session-id <new id>` or `--resume <id>` ([CLI reference][cli]). For a Gemini started by hand without one, it takes
the newest conversation in that folder written since the process started.

Working or waiting comes from the terminal title Gemini sets: `✦` working, `✋  Action Required`, `◇  Ready`
([configuration reference][conf], `ui.dynamicWindowTitle`, on by default; source `packages/cli/src/utils/windowTitle.ts`).
The app's name for the agent goes in that title through `CLI_TITLE`. Where the title can't be read (title switched
off, another terminal app), the conversation file decides: a message without a reply yet, or an unfinished tool call,
is working. Gemini's sign-in and "trust this folder?" screens show "Ready" in the title, so before the first message
the app also looks at the screen.

Typing: Gemini's input box is the `>` line between a row of `▄` and a row of `▀` (`!` in shell mode, `*` with
auto-approve), with grey hint text when empty (source `packages/cli/src/ui/components/InputPrompt.tsx`). The app
reads it to check that a paste landed, and the conversation file grows the moment Gemini takes a message.

## Limits

- **Working rules.** Gemini has no option that adds a file to one session's instructions. Its ways are `GEMINI.md`
  files in `~/.gemini` or in project folders ([GEMINI.md guide][md]), which the app would have to write into, and
  `GEMINI_SYSTEM_MD`, which replaces Gemini's own core instructions instead of adding to them ([system prompt][sys]).
  So the rules are not given. Putting them in a `GEMINI.md` yourself works for every Gemini agent.
- **Opening instruction on a reopened conversation.** Gemini 0.71.1 records a `-i` message given with `--resume` in a
  second file without a header (seen in testing), so the app never combines them.
- **Copies.** Gemini can't reopen a conversation as a copy; the app copies the file under a new id itself.
- **Two agents in one repo** share the folder: Gemini's `-w` needs `experimental.worktrees` switched on ([worktrees][wt]).
- **Plan name.** Gemini keeps no record of the plan (Pro, Ultra); Settings shows the Google address it signed in
  with (or "an API key", "Vertex AI"), and the plan is whatever you name the account.
- **Scripted runs.** Gemini doesn't mark `gemini -p` runs in its files, so they appear in History.
- **Approval questions** ("Apply this change?") are shown as "needs an answer in its terminal": answer them in the
  agent's terminal. The manager doesn't press them.

## First real run: checklist for the user

1. Install Gemini CLI: `npm install -g @google/gemini-cli`. Check: `gemini --version` prints a number.
2. Open the Agents app, Settings, Accounts. Type a name (e.g. "Google Pro"), choose "Gemini" beside it, press Add account.
   It shows "Not signed in" with the folder `~/.gemini`.
3. Press Sign in. A terminal opens in the app. Working looks like: a row called "Sign in: Google Pro" with the plan name,
   saying "asking whether to trust this folder". Pick 1 (trust). Gemini restarts and the row says
   "showing its sign-in screen".
4. Choose "Sign in with Google" and finish in the browser. Working looks like: Gemini's input box ("Type your message")
   in the terminal, and the account in Settings now says "Signed in as" your Google address.
5. Close the sign-in terminal. Start a new agent on "Google Pro" with a short harmless task. Working looks like: the row
   shows "Google Pro", "working" while it answers, then "waiting for you" with its reply under the name.
6. Line up a second message while it works. Working looks like: it goes in by itself when the first answer ends.
7. Ask it to write a file. Working looks like: "needs an answer in its terminal" until you approve in its terminal.
8. Close it, find it in History, reopen it. Working looks like: the whole conversation is there and it answers a new message.
9. Let it stop with a question for you. Working looks like: the Manager thread shows its reply, and an answer picked there arrives in the agent.

If a step looks different, the terminal shows what Gemini said; the app's own log is `~/.claude/vibe/ui-server.log`.

## Sources

Documentation pages, as shipped inside the Gemini CLI 0.71.1 package (`bundle/docs/`) and published at geminicli.com/docs:

[conf]: https://geminicli.com/docs/reference/configuration/
[ent]: https://geminicli.com/docs/cli/enterprise/
[sess]: https://geminicli.com/docs/cli/session-management/
[cli]: https://geminicli.com/docs/cli/cli-reference/
[md]: https://geminicli.com/docs/cli/gemini-md/
[sys]: https://geminicli.com/docs/cli/system-prompt/
[wt]: https://geminicli.com/docs/cli/git-worktrees/

- Configuration reference (`reference/configuration.md`): `GEMINI_CLI_HOME`, `general.sessionRetention`, `ui.dynamicWindowTitle`, `security.auth.selectedType`, `privacy.usageStatisticsEnabled`.
- Enterprise guide (`cli/enterprise.md`): one config folder per user or job with `GEMINI_CLI_HOME`.
- Session management (`cli/session-management.md`): where conversations are kept, `--resume <id>`, sessions belong to a folder.
- CLI reference (`cli/cli-reference.md`) and `gemini --help`: `--session-id`, `--resume`, `-i`, `-w`.
- GEMINI.md (`cli/gemini-md.md`) and system prompt override (`cli/system-prompt.md`): the two ways to add instructions.
- Git worktrees (`cli/git-worktrees.md`).

Source files (names as they appear in the published bundle of @google/gemini-cli 0.71.1):
`packages/core/src/services/chatRecordingService.ts`, `packages/core/src/utils/sessionUtils.ts`,
`packages/core/src/config/storage.ts`, `packages/core/src/config/projectRegistry.ts`, `packages/core/src/utils/paths.ts`,
`packages/core/src/code_assist/oauth2.ts`, `packages/core/src/code_assist/oauth-credential-storage.ts`,
`packages/cli/src/utils/windowTitle.ts`, `packages/cli/src/ui/components/InputPrompt.tsx`,
`packages/cli/src/ui/components/ToolConfirmationQueue.tsx`.
