# claude-context-handoff

Claude Code hooks that hand a long session over to a fresh agent before its context fills up, instead of letting
auto-compaction replace the conversation with a summary.

At 400K tokens the agent is asked to write down where the work stands, at its next stopping point. Inside
[herdr](https://herdr.dev), a terminal workspace manager for agents, it is then replaced in the same pane by a new agent
with the same name, flags, model, effort and account, which reads the handoff and goes on. You do nothing. Without herdr,
you type `/clear` and the fresh context starts from the handoff.

Decisions go in a separate log that all the agents on the same work read and add to: what you decided, and what was ruled
out and why. If an agent drops a rule of yours from the list of those in force, a hook makes it say why or put it back.

Three optional parts build on that:

- `orch` keeps an orchestrator and its worker agents moving, and wakes or reports the ones that stall.
- Two skills, `/orchestrate` and `worker`, hold a workflow from spec to merge, with a review by another provider's model.
- A Discord bot sends the agents' questions and problems to your phone, and you answer there.

It is plain Python with no dependencies, for Linux and Windows. Apart from Discord and the outside review, nothing leaves
your machine that Claude Code doesn't send already.

## What it changed, in numbers

These come from the author's own use since 2026-10-24, on up to three machines, mostly with Opus and Sonnet on large repos.
Yours will differ.

| | Result | Where it comes from |
| --- | --- | --- |
| Cost | 18.8% less: $3,269 instead of $4,024 over 161 takeovers | API list prices, the main conversations only. The $4,024 is a model: the same agents going on and compacting at 566K. Other assumptions give 18 to 21%. Writing and reading the handoffs is counted |
| Time to hand over | 1.7 min to write the handoff (median), then 15 s until the new agent works | the same 161 takeovers |
| Reliability | 7 of about 1,200 takeovers failed | one machine's log. Until 2026-12-16 a failed one stayed failed, once for 3.5 hours. Now it is retried |
| Compaction | 2 of 440 sessions still compacted | takeover transcripts since 2026-11-15 |
| Lost context | no significant loss in 26 takeovers reviewed in depth, a few small slips | four chains of agents. Messages that look like the user correcting the agent were 10.9% in first agents and 9.9% in their successors |
| Reading a long decision log | 23 KB instead of 51 KB (median), 77 KB instead of 298 KB at worst | calculated for 377 past takeovers, for the list of decisions in force that replaced an index |

Whether the workflow gives better code than a single agent hasn't been measured. One example of what the outside review
finds: three rounds on a pull request of this repo whose own tests all passed returned 38 findings, some of them twice, and
all were confirmed.

## Quick start

You need Claude Code, Python 3.8 or newer and git. herdr is needed for automatic takeovers and for `orch`.

```bash
git clone https://github.com/Bogzx/claude-context-handoff.git
cd claude-context-handoff
./install.sh        # Linux, or Windows from Git Bash
```

Sessions you start from now on have it. To see it work without filling a context, start one in a herdr pane with a tiny
threshold and give it a small task:

```bash
HANDOFF_SOFT_TOKENS=1000 claude
```

The agent writes its handoff and ends its turn, and a few seconds later a new agent reads it and goes on. The files are in
`~/.claude/handoffs/`. The variable isn't passed on, so the new agent has the normal threshold.

If your model's window is 200K, the defaults never fire. Set lower ones under `env` in `~/.claude/settings.json`, for
example `HANDOFF_SOFT_TOKENS` `110k` and `HANDOFF_URGENT_TOKENS` `140k`. The installer keeps values that are already there.

What to read next:

| You want | Read |
| --- | --- |
| the handoffs, nothing else | [Stages](#stages), [Takeover](#takeover-inside-herdr), [Decision log](#decision-log) |
| several agents on one goal | [The workflow](#the-workflow-skills), [Orchestration runs](#orchestration-runs-orch) |
| alerts and answers on your phone | [Discord](#discord) |
| other thresholds | [Configuration](#configuration) |
| to remove it | [Uninstall](#uninstall) |

"The owner" below is the person the agents work for: you.

## Stages

| Context | What happens |
| --- | --- |
| 400K (`HANDOFF_SOFT_TOKENS`) | Soft notice: write the handoff once the current unit of work is complete and verified. |
| 550K (`HANDOFF_URGENT_TOKENS`, default 50K before compaction) | Urgent notice: write or refresh the handoff now. |
| ~600K | Claude Code auto-compacts (`CLAUDE_CODE_AUTO_COMPACT_WINDOW=633000`). |

The notices are added as context after a tool call (PostToolUse) or block the Stop at the end of a turn. A Stop is
blocked at most once per stage while the handoff is still unwritten. Subagents are ignored; only the main
conversation is tracked.

The token count is the input side of the latest main-chain API call in the transcript
(`input_tokens + cache_read_input_tokens + cache_creation_input_tokens`). After a compaction it reads 0 until the
next call.

Each notice includes an 8-section template for the handoff: goal and scope (quoted verbatim), environment, progress,
specs and key facts, open questions, ideas, next steps, and claims to verify first. It also gives the rules for the
decision log.

## Takeover inside herdr

At the first Stop after the handoff has been written, the hook starts a detached process
(`context-handoff.py --respawn <job>`) that:

1. reads the herdr agent name of the pane and waits until the agent is no longer working (up to 30 minutes:
   another Stop hook, such as `/goal`'s, can keep the turn going). If it is still working, is at a dialog, or started
   background tasks after the handoff, the takeover is postponed: the hook's state is reset, so the next turn end
   tries again;
2. sends `/exit` (then SIGTERM, then SIGKILL, only if the process is still `claude`);
3. waits for herdr to release the pane, archives the handoff as the next `gen-NN.md` in the lineage folder, and adds a
   generation line to the decision log;
4. types `HANDOFF_LINEAGE=<lineage folder> CLAUDE_CONFIG_DIR=… claude <original flags> --model <live model> --effort
   <live effort>` into the pane with `herdr pane run`;
5. waits until the new agent is idle, restores the old name, and prompts it to read the decision log (see below), then
   the archived handoff, and continue. The prompt also names the pane's `orch` run, if it has an active one;
6. checks that the new agent started working. If not, it presses Enter, then sends the prompt once more, and then
   fails loudly. On 2026-11-02 a takeover prompt was typed but never submitted, and the pane sat unstarted for 9 hours
   while the log said "respawned";
7. if the old session had an unmet `/goal`, sends `/goal <condition>` again. It is queued behind the takeover prompt,
   and Claude Code runs it as the command (checked live on 2026-11-05). A `/goal` is per session, so without this it
   ended at the first takeover.

The relaunch keeps the original command-line flags but drops the session identity (`--resume`, `--continue`,
`--session-id`, `--fork-session`) and the old initial prompt. The model is taken from the transcript, so a `/model`
switch carries over, and the effort comes from the hook input or `$CLAUDE_EFFORT`. The account carries over through
`CLAUDE_CONFIG_DIR`, which `claude-acc N` sets for accounts above 1. It goes in as a prefix on the
command only, so a later command in the same pane is not affected. Account 1 is the unset default, so on Linux its
command starts with `env -u CLAUDE_CONFIG_DIR`: a shell that exports another account's folder would otherwise win.

Every takeover is logged in `~/.claude/handoffs/respawn.log` and `events.jsonl`. A failure is logged there too,
raises a herdr notification and goes to the owner's notify command (see [Alerts](#alerts)). A postponed takeover is
logged as `postponed: <why>`.

### Failed takeovers

Fewer than 1 takeover in 100 fails, but until 2026-12-16 a failed one never ran again: one orchestrator pane was silent for
3.5 hours. Now the job is kept in `~/.claude/handoffs/takeovers/<pane>.json`, and `orch watchdog` goes on from where it
stopped:

- the pane is empty and its shell waits for a command: it starts the new agent;
- the new agent is up but never got its prompt: it sends the prompt;
- the old agent would not exit and is idle: it tries the whole takeover again. If the user opened that session again,
  it waits until the session has ended a turn.

It waits while something else runs in the pane or a dialog is open. It drops the job when there is nothing left to do:
another session is in the pane, the new agent has worked already, the handoff was read by a `/clear`, or 24 hours have
passed. Only the watchdog retries. The old session's turn end starts a takeover again only for a handoff written after
the failure, and never while one runs in the pane. After three failures with the same handoff it is left to the owner;
each failure alerts and says which try it was and what was in the pane.

The watchdog's systemd unit has `KillMode=process`, because by default systemd would end the retry with the unit. On
Windows a pane without an agent is only retried if herdr reports its foreground process group; that is not tested.

### Claude Code's agents view

The left arrow on an empty prompt moves the conversation to a background session and turns the pane into Claude
Code's agents view. The terminal title then ends in `claude agents`. What is typed in that view starts a new session,
so a takeover never types there: it is postponed before `/exit`, and a new agent in the view is treated like one at a
dialog. The shell line is only sent to a pane that herdr has released. If an agent stays in the pane after `/exit`, the
takeover fails and nothing is typed.

A background session (`CLAUDE_CODE_SESSION_KIND=bg`) inherits the pane's `HERDR_PANE_ID`, but the pane doesn't run it,
and its nearest `claude` process is the daemon that hosts all of them. It gets no takeover: its turn end raises a
`respawn-failed` alert instead. A session opened from the view looks like any conversation in the pane, so a prompt
sent to the pane reaches that session.

### Background tasks

`/exit` would kill background tasks, so the takeover waits until none are running. The handoff notice asks the agent
to stop the background tasks and monitors it started before ending its turn, after recording any that should be
restarted (exact command or condition). If tasks are still running at the Stop, the hook blocks once with the list
and asks again. After that it only shows "the respawn waits for N background task(s)", and the takeover happens at
the first turn end after the last task is gone. Scheduled `/loop` jobs don't block; the template records them so
the new agent can recreate them.

For an orchestrator this means its `orch wait`: it stops it, and the new orchestrator re-arms it. The `orch` run
itself is keyed by pane and carries over.

## Decision log

Before 2026-10-26 each handoff carried its own Decisions and Ruled out sections, and every generation rewrote them from
memory, so they shrank with each takeover. The orchestrator in pane p6Z (#1016) listed the owner's decisions with
dates and nine ruled-out approaches with reasons in its first handoff. The second kept six of the names and none
of the reasons. The third pointed to "spec + build doc for the full list" and kept none of the nine. A worker in pane
p7X went from about 50 lines of design decisions in generation 4 to none of them in generation 5.

Now each piece of work gets a lineage folder, and its decisions go in `decisions.md` there:

- What a new agent reads: the whole log while it is up to 30 KB. Past that, `in-force.md` and the log from the
  generation that just finished. The older part stays and is searched by D-number or keyword when the work needs it.
- `in-force.md` has one line per decision that still binds, at most 10,000 characters, edited in place. A decision
  leaves it only when a new log entry names it, because it was replaced or no longer affects the remaining work. Until
  2026-12-16 a new agent read an index instead, the first line of every entry ever made, which reached 254 KB in one
  project. On the 377 past takeovers with a log over 30 KB, the median reading falls from 51 KB to 23 KB and the
  largest from 298 KB to 77 KB, counting a full list each time.
- Status stays out of the log: takeover checks, finished tasks, merges, test results and waits go in the handoff. In a
  sample of 52 entries from before this rule, 21 were status.
- One entry per decision, numbered D1, D2, … across generations: date and time, who decided (the user, quoted
  verbatim, or the agent), what was chosen or ruled out, and why, with the evidence for a ruled-out approach.
- Append-only. Earlier entries are never edited, shortened or removed; a changed decision gets a new entry that names
  the one it replaces.
- The hook creates the log with these rules at the top. At each takeover, `/clear` or compaction that consumes a
  handoff, it adds a `## Generation N` line and keeps copies of the log and the list (`.decisions.sealed`,
  `.in-force.sealed`).
- When the handoff is written, the Stop is blocked once if the log no longer starts with that copy (entries were
  edited or removed) or has nothing new since it, and tells the agent to restore the entries or add this session's.
  The same block covers the list: never filled, over its limit, missing a decision that no new entry names, missing a
  decision of the user that no entry ends ("no longer in force: D3", "replaces D3"), or holding a line without a
  D-number. The last two came from the first list made out of an old log (2026-12-16): it had lost two of the user's
  standing permissions, and nothing noticed. Whose decision an entry is comes from the first name in it, "user" or "owner".

Which lineage a session belongs to:

- A takeover passes the folder to the new agent through `HANDOFF_LINEAGE`, read only at `startup`.
- A `/clear` that consumes a pending handoff, or a compaction, keeps the folder.
- Anything else, such as a `/clear` that gives a worker a new task or a fresh `claude`, starts a new lineage at its
  first notice. That keeps one pane's unrelated tasks out of the same log.

The log stays in `~/.claude/handoffs`, not in the repo. Several agents share a worktree, every repo would get
untracked files, and logs can mention prod details. Decisions the project needs beyond one piece of work still belong
in the repo's own docs.

## The workflow (skills)

`/orchestrate <goal>` (`skills/orchestrate/`) makes an agent run a fleet. Every feature takes the same route:

1. A spec agent writes the spec, with numbered acceptance criteria.
2. The same agent writes the relevant unit, integration and E2E tests from it, before there is code. They have to fail for
   the right reason.
3. Another agent implements until those tests pass. It may not change them.
4. The orchestrator checks the diff and runs the full suite.
5. A model from another provider reviews the PR (`orch review`).
6. Merge, then a check where it runs.

A bug fix starts with a failing test and joins at step 3. `SKILL.md` is short; the spec, brief, fleet and review files
under `references/` are read at their stage. The `worker` skill (`skills/worker/`) has the rules for the agents that get
the briefs. Hard limits such as secrets, production and "ask first" stay in your own `CLAUDE.md`.

### Outside review (orch review)

`orch review --intent docs/specs/<spec>.md [--base origin/main] [--head HEAD] [--out report.json]` clones the repo into a
temporary folder, so the reviewer gets tracked files only, and adds the diff and the spec. It asks `agy` on
`gemini-4-neon-high` first, then `codex` in its read-only sandbox if `agy` gave no review. `--by agy` or `--by codex`
picks one, and `--model` another model. `agy` can run Claude models too, which is allowed but gets a note: that is not
another provider.

It exits 0 on approve, 1 when changes are wanted, 2 when it refuses to start and 3 when nobody gave a review. `agy` exits
0 with an empty answer when it was denied a tool, so only an answer in the expected form counts. The code goes to that
provider: decide per repo whether that is fine.

## Orchestration runs (orch)

`hooks/orch.py`, installed as `~/.local/bin/orch`. It came from an audit of four orchestrator runs (2026-11-05). The
orchestrators sat idle for hours while their workers waited: watchers killed under memory pressure (14.4 h), a takeover
that never started (9 h), a home-made wait loop kept alive by a leftover shell (6.8 h), an approval question parking
the whole fleet overnight (11.8 h), and "today's work is done" with three workers on standby.

| Command | What it does |
| --- | --- |
| `orch run start --until 09:00 --goal "..." --workers w17:pB7=builder,...` | Registers the run of the orchestrator in this pane (`--until` takes `HH:MM`, `YYYY-MM-DD HH:MM` or `+4h`). `run set`, `run stop` and `run show` change, end or show it. |
| `orch wait` | The orchestrator's one background watcher. It returns when a worker's turn ended with nothing left running, a worker is blocked at a dialog, a pane lost its agent (3 min), a worker has waited 90 min on its own job, a `--check '<cmd>'` exits 0, or after the 30 min heartbeat. It prints one line per worker. An event is reported once: the next wait doesn't repeat it (`--reset` does). |
| `orch park <pane> --reason "..." [--until HH:MM]` | Standby with a reason. It ends at the worker's next turn end or at `--until`. `orch unpark` ends it. |
| `orch ask "<question>" --option "Deploy" [--danger deploy] --option "Not yet"` | Logs a question for the owner in the run and alerts the owner, with an id and the options. It takes one decision, at least two options and at most 600 characters, so it can be answered from a phone. `--danger` (`none`, `deploy`, `prod`, `destructive`) applies to the option before it. `--default "<option>" --by <time>` says what you go ahead with: see below. `--evidence '<json>'` (repeatable) says what backs the question: `{"kind": "pr", "label": "#12 checks 14/14", "pane": "w1:p2", "tab": "diff", "ok": true}`, with `kind` `pr`, `branch`, `files` or `tests`, `tab` `report` or `diff`, and only `kind` and `label` required. `--rule D27` names the owner rule it touches. |
| `orch answer <id> "<text>"` | Records the owner's answer and prompts the agent that asked. Run in the pane that asked, it only records: an agent closes a question this way when the owner answers in its chat. An answered question can't be answered again. |
| `orch status [--json]`, `orch last <pane>` | The fleet with the run's open questions, and a worker's last message and background tasks. `--json` also has each agent's latest report and account, and pending account switches. |
| `orch account [<pane> <N>] [--now \| --when-idle \| --at-handoff]`, `orch account --default N`, `orch account --name N NAME` | Which Claude account (`claude-acc N`) an agent runs on, and moving it to another one (see Accounts). |
| `orch usage [--json] [--hours 24]`, `orch usage capture` | Account limits and tokens per agent (see Usage). |
| `orch review --intent FILE [--base REF] [--head REF] [--by agy\|codex] [--out FILE]` | A read-only review by another provider's model (see Outside review). |
| `orch watchdog [--dry-run]` | One watchdog pass. A systemd user timer runs it every 5 minutes. |

Inside herdr, the Stop hook writes `~/.claude/handoffs/agents/<pane>.json` at every turn end, with the session, the
background tasks still running and the last message. SessionStart writes it too. This is how `orch` tells a finished
worker from one waiting on its own job. A file from another session than the pane's current agent is ignored.

The watchdog only looks at registered, unexpired runs and does nothing for any other pane. When a run's orchestrator is idle,
it prompts it if any of these hold:

- an unparked worker has been idle for 10 minutes with nothing running;
- a worker has been at a dialog for 10 minutes, has had no agent for 5, or has waited 90 minutes on its own job;
- the orchestrator's last turn ended with no background task (nothing would wake it) 5 minutes ago and a worker is
  idle;
- the orchestrator has been idle for an hour.

It prompts at most every 15 minutes. After three prompts in a row about the same problem, it alerts the owner and
slows down to hourly. It also alerts the owner, without prompting, when the orchestrator pane has had no agent for 5
minutes or has been at a dialog for 10. When the run's end time passes, it marks the run ended and alerts once.

A question asked with `--default "<option>" --by <time>` says what the agent goes ahead with. The owner can answer
until then. With no answer, the watchdog's next pass closes the question with that option, marks it `by_default` and
prompts the asker with the answer marked "(default, no reply by HH:MM)". An asker that is gone or at a dialog gets it
at a later pass. The default has to be one of the question's options with no `--danger`: silence never
approves a deploy. A default needs a run.

### Alerts

Everything goes to `~/.claude/handoffs/events.jsonl`, one JSON object per line: `time`, `host` (the hostname), `kind`, `pane` (null when no agent is concerned), `title`, `body`,
plus the fields of its kind:

| Kind | Written when | `pane` | Extra fields | Alert |
| --- | --- | --- | --- | --- |
| `run-start`, `run-set`, `run-stop` | `orch run` changes a run | orchestrator | | |
| `run-ended` | the watchdog finds the run past its end | orchestrator | | yes |
| `orch-missing`, `orch-blocked` | the orchestrator pane has no agent, or sits at a dialog | orchestrator | | yes |
| `nudge` | the watchdog prompts an idle orchestrator | orchestrator | | |
| `orch-not-acting` | the same problem after several nudges, or the nudge could not be sent | orchestrator | | yes |
| `orch-stopped` | the watchdog finds the orchestrator at its usage limit, in the agents view or at the trust question: once per stop, and it isn't nudged while stopped. A stop ends when the orchestrator has been seen going on for 5 minutes, or when what stopped it changes. For the trust question this replaces `orch-blocked` | orchestrator | `state` (`limit`, `agents_view`, `trust`) | yes |
| `ask` | `orch ask` | the agent that asks | `id`, `question`, `options` (`label`, `danger`), `default`, `default_at`, `evidence`, `rule` | yes |
| `answer` | `orch answer`, or the watchdog taking a question's default | the agent that asked | `id`, `by_default` | |
| `report` | the MCP `report` tool | the agent | `report` | |
| `account` | a switch is queued, asked, resumed or done, or the default changes | the agent; null for the default | `account`; `when` (`handoff`, `idle`, `now`); `how` (`handoff`, `resume`) when a switch starts; `reason` (`spill`, `limit`) when the spill rule queued it; `session` after a resume | |
| `account-failed`, `respawn-failed` | a switch or takeover failed | the agent | | yes |
| `respawn` | a takeover started its fresh agent | the agent | | |
| `respawn-dialog` | a takeover's new agent waits at a dialog | the agent | | yes |
| `spill` | the spill rule is set, turned off, fires or clears | null | when it fires: `window`, `used`, `since` | when it fires |
| `test` | `orch notify` | null | | yes |

The alerts for the owner also raise a herdr notification and run the notify command, if there is one:
`$ORCH_NOTIFY_CMD`, else an executable `~/.claude/handoffs/notify`. It is called as `<command> <title> <body>` with
`ORCH_EVENT_KIND` set and the whole event as JSON in `ORCH_EVENT`.
`orch notify <title> <body>` sends a notice that needs no answer, or a test.

### Discord

Each orchestrator run gets a thread in one channel of your Discord server, named after the project, the machine and the
goal. Its questions and problems appear there, and what you write there goes to that orchestrator and no other.

| You write | What happens |
| --- | --- |
| a reply to a question: `2`, or your own words | it is the answer, and the agent that asked is told |
| the full name of an option that deploys, touches production or deletes | it is picked. Its number is refused |
| anything else in a thread | that orchestrator gets it as a message, and its answer comes back in the thread. It approves no deploy, production write or deletion |
| `status` in a thread, or in the channel | that run with its workers, or every run. No agent is interrupted |

An agent that isn't in a run gets a thread of its own when it asks something, and a script's `orch notify` goes to a thread
called "<machine> / alerts", so no alert lands in the channel itself. While nothing runs and nothing is open, Discord
isn't contacted at all.

To set it up, about five minutes:

1. Make a server for this (in Discord: "+", "Create My Own"). Keep it private.
2. In the [developer portal](https://discord.com/developers/applications), create an application. Under "Bot", turn on
   "Message Content Intent", then "Reset Token" and copy the token.
3. Under "OAuth2", "URL Generator", tick `bot`, then View Channels, Send Messages, Create Public Threads, Send Messages in
   Threads, Read Message History and Add Reactions. Open the URL it makes and add the bot to your server.
4. In Discord's settings, under "Advanced", turn on "Developer Mode". Now a right click on your name and on the channel
   offers "Copy User ID" and "Copy Channel ID".
5. Put the three values in `~/.config/orch/.env` on every machine that runs agents, then `chmod 600` the file:

   ```
   ORCH_DISCORD_TOKEN=...
   ORCH_DISCORD_USER=...
   ORCH_DISCORD_CHANNEL=...
   ```

6. `orch discord check` says what is missing, if anything. `orch notify "Hello" "from my machine"` sends a test.

To turn it off, remove those lines.

The bot listens to your user ID only. Still, whoever gets into your Discord account can write to agents that may run without
permission prompts, so turn on two-factor login there. Several machines can share the bot and the channel: each handles its
own runs. `orch-discord.timer` looks for messages every 30 seconds (every minute on Windows), so an answer takes up to that
long. The spec is in `docs/specs/2026-12-16-discord-answers.md`.

### Turn-end reports (MCP)

`hooks/orch_mcp.py` is a small MCP server (stdio, standard library only) that `install.sh` registers at user scope
as `orch`. It takes the agent's pane from `HERDR_PANE_ID` and offers no tools outside herdr. Its one tool, `report`,
takes the agent's state at the end of a working turn. It goes into `report` in `~/.claude/handoffs/agents/<pane>.json` (the Stop hook keeps it there when it rewrites the file) and into
events.jsonl as kind `report`. `summary` (one line) is required; everything else is optional:

| Role | Fields |
| --- | --- |
| orchestrator | `state` (`working`, `waiting_on_workers`, `waiting_on_owner`, `done`), `waiting_on` [{`who`, `what`, `eta`}] |
| worker | `status` (`done`, `partial`, `blocked`), `tests` [{`cmd`, `passed`, `failed`}], `changed_files`, `needs_live_test`, `issues_for_others` [text] |

`role` is taken from the pane's run (orchestrator or worker) unless the call sets it. A report that doesn't fit the
schema is refused with the reason, so the agent can fix it. Questions for the owner go through `orch ask`.

The Stop hook asks for the report. When an agent is the orchestrator or a worker of an active run, its turn used
tools, and that turn didn't call `mcp__orch__report`, the hook blocks the turn's end once with a one-line reason.
Turns that only chatted are left alone, and so are turns while a handoff is due or a takeover is starting, and
sessions that don't run the `orch` server: the hook looks for an `orch_mcp.py` child of the session's claude
process, so a session started before the install is never asked for a tool it doesn't have. A turn is never blocked
twice in a row.

For the orchestrator's CLAUDE.md:

> End each working turn with the orch `report` tool: a one-line summary, your state and who you are waiting on.
> Ask the owner with `orch ask "<one decision>" --option ... --option ...` and keep working.

### Accounts

`claude-acc N` runs Claude Code as account N: account 1 is `~/.claude`, account N is `CLAUDE_CONFIG_DIR=~/.claude-N`,
which shares everything with `~/.claude` except the login and `.claude.json`. Each account has its own 5-hour and
7-day limits. The status file records which account each agent runs on.

`orch account <pane> N` moves an agent to account N in one of three ways:

- `--at-handoff` (the default): the next takeover starts under account N. It costs nothing extra but may be hours
  away.
- `--when-idle`: at the agent's next turn end (the Stop hook) or, if it is already idle, at the next watchdog pass.
  An agent with 60K tokens of context or more is asked for its handoff, and the takeover starts the fresh agent on
  account N, which reads the handoff instead of re-reading the whole conversation there. A smaller context, an agent
  that hit its usage limit, or a handoff still unwritten 30 minutes after the request gets a `--now` switch instead
  (the watchdog spends up to 200 s per pass on those). Each choice is logged with its reason.
- `--now`: only for an idle agent with no background tasks. The agent exits, `claude-acc N --resume <session>` starts
  in the same pane with the same flags, model and effort, and orch checks that it came up. The first turn after it
  re-reads the whole context uncached on the new account.

Pending switches are kept in `accounts.json` and shown by `orch status --json`. Every switch is logged as kind
`account`; a failed one is pushed. When the new account hasn't trusted the folder yet, the new agent stops at Claude
Code's trust question, and the question has to be answered in the pane. A `--now` switch reports that at once. A
takeover pushes a `respawn-dialog` alert and waits up to 15 minutes for the answer, then sends its prompt.
`orch account --default N` records the account for new agents. `orch account --name N NAME` gives account N a short
name (default "Acct N"; `""` resets it), shown by `orch account`, `orch status --json` (`account_names`), `orch usage`.

`orch account --spill 1:98:2` uses account 1 until it is nearly full, then moves its agents to account 2. When
account 1's week or 5-hour window reaches 98%, every agent on account 1 gets a pending `--when-idle` switch to
account 2. Only fresh data counts: a stale `usage.json` or a window that has already reset is treated as unknown.
The rule ends when a fresh reading is under the threshold, or when the window that fired it resets. That needs no
reading, because by then every agent may have left the account.
The trigger is pushed once (kind `spill`). An agent on account 1 whose last turn ended with Claude Code's limit
message ("You've hit your weekly limit · resets ...", an API error `rate_limit` in the transcript) is resumed on
account 2 at the next pass. The account of each agent is read from its claude process (`CLAUDE_CONFIG_DIR`).
`--spill off` turns the rule off and drops the switches it queued. The rule and whether it has fired show in
`orch account --json` and `orch status --json`.

On a machine with a spill rule, a takeover starts on the pending switch's account if there is one. Otherwise it
starts on account 2 while the rule is active, and on the default account (`orch account --default`, 1 unless set)
once account 1 is back under the threshold. New agents should start with `claude-acc $(orch account --for-new) ...`;
an agent started on account 1 while the rule is active is moved by the watchdog anyway.

The rule's progress shows as `spill` in `orch status --json` (when it fired, `moved` of
`total`). Each agent also gets a `spill` entry:
- `moved_idle` or `moved_limit`, with how (handoff, resume or by hand) and when;
- `waiting`, with what on: working, own job running, writing its handoff, or the next watchdog pass;
- `cant_move`, with the error. A resume that failed is not retried until the rule fires again.

An agent found running on the target anyway, because its pane was restarted there or its dialog was answered, counts
as moved by hand.

### Usage

The statusline command gets the account's limits on stdin (`rate_limits.five_hour` and `rate_limits.seven_day`, each
`used_percentage` and `resets_at` in epoch seconds, present while the API reports them). Add this line to
`~/.claude/statusline.sh`, after it has read its input into `$input`:

```bash
printf '%s' "$input" | python3 ~/.claude/hooks/orch.py usage capture >/dev/null 2>&1 &
```

`orch usage capture` keeps the latest limits per account in `usage.json` and adds a line to `usage-history.jsonl`
at most every 5 minutes per account. It prints nothing and ignores input it can't read.

A statusline repeats its session's last limits on every refresh for as long as the session stays open, so an idle
session can report a value that is days old. A reading is therefore dated by the session's last API response in its
transcript, never by the capture, and only a newer reading replaces the stored one. A reading whose response can't be
found is dropped. An account counts as stale once its reading is 10 minutes old: no session on it has had an API
response since, on this machine.

Account numbers are local to a machine. `login` in `orch account --json` and `orch usage --json` is a hash of the account's login and organization (null without a login), and it is what says that two
machines share an account.

`orch usage --json` reports, per account and window, the percentage used, the reset time, the burn rate over the last
1-2 hours of history, the projected time to 100% and whether that comes before the reset. It also counts tokens
(input, output, cache read, cache write) and an API-equivalent cost per agent, orchestrator and worker, run, day,
account and machine, from the transcripts in `~/.claude/projects`. Each window lists the agents that spent in it
(`agents`): their share of this machine's cost there, the points that share stands for (`estimated_points`), and their
points in the last hour and today (`points_last_hour`, `points_today`: their cost then times the window's points per
dollar). Every account orch knows is listed, with `windows: {}` until a statusline has run on it. Sessions are
matched to panes through the status files, herdr and the lineage folders, and to accounts through the status files
and the statusline. The cost is an estimate from list prices (`PRICES` in `hooks/orch_usage.py`), not a bill, and the
shares only count this machine. Transcripts are read incrementally (`usage-cache.json` keeps the offsets and 10-minute
buckets for 8 days, and older files are skipped). On one machine, with 4.4 GB of transcripts, the first pass took 7 s and
the next one under a second.

## Outside herdr

There is no takeover. The user is told the handoff is ready. On `/clear` or after a compaction, SessionStart injects
the handoff into the fresh context, archives it in its lineage folder, and points to the decision log. A handoff over
9,000 characters is not inlined; the agent is told to read the file first. A new session (`startup`) only gets a
one-line pointer to an unread handoff.

## Install

Requirements: Linux or Windows, Python 3.8 or newer (Ubuntu 20.04 has 3.8, so keep the scripts 3.8-compatible), and herdr for
the takeover. From the clone:

```bash
./install.sh                          # this machine, Linux or Windows (Git Bash)
./install.sh user@host2 user@host3   # other machines over ssh (Linux hosts)
```

The OS is detected: `install.sh` hands over to `install.ps1` on Windows, and `hooks/orch_os.py` holds what differs at
run time. See [Windows](#windows) for what that changes.

`install.sh` copies `hooks/` into `~/.claude/hooks/` and the two skills into `~/.claude/skills/`, links `~/.local/bin/orch` to `orch.py`, installs and starts the
`orch-watchdog.timer` systemd user unit, registers the `orch` MCP server at user scope in every account
(`claude mcp add --scope user orch -- python3 ~/.claude/hooks/orch_mcp.py`, skipped where it is already there), and
runs `context-handoff-install.py`, which merges the hooks and env into `~/.claude/settings.json`. For other hosts it copies the files to `~/.cache/claude-context-handoff` there and runs the
same script. It is idempotent and backs up the settings to `settings.json.bak-<timestamp>`
whenever it changes them. It adds:

- `env`: `CLAUDE_CODE_AUTO_COMPACT_WINDOW=633000`, `CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS=400000`, unless you have set them
- `hooks`: `python3 ~/.claude/hooks/context-handoff.py` on SessionStart (matcher `^(startup|clear|compact)$`),
  PostToolUse and Stop. Existing hooks are left alone.

Running sessions pick up the settings at their next start.

Account 2 shares the hooks and settings: `claude-acc` symlinks `~/.claude-2/settings.json` and `~/.claude-2/hooks`
to `~/.claude`. Its MCP servers live in its own `~/.claude-2/.claude.json`, which is why `install.sh` registers `orch`
in each account.

Several accounts are optional: `claude-acc` is the author's own small wrapper and isn't in this repo. Without it you have
account 1, and everything else works the same.

`~/.claude/skills/orchestrate` and `~/.claude/skills/worker` are replaced at every install, so rename skills of your own that
have those names. Your rules for agents belong in your `~/.claude/CLAUDE.md`, which the skills defer to.

To change the hook, edit it here, commit, then run both install commands above.

### Uninstall

`./uninstall.sh` (Linux) stops the timers and removes the hooks, `orch`, the skills, the MCP server and the settings it
added. Your handoffs and decision logs in `~/.claude/handoffs` stay, and so does `~/.config/orch`. On Windows, unregister the
tasks (below), then run `python ~/.claude/hooks/context-handoff-install.py --remove`.

### Windows

From PowerShell, `powershell -ExecutionPolicy Bypass -File install.ps1`; from Git Bash, `./install.sh`. It takes the
same steps as on Linux, with these differences:

| | Linux | Windows |
| --- | --- | --- |
| Watchdog | `orch-watchdog.timer` | scheduled task `orch-watchdog`, every 5 minutes while logged on |
| `orch` | link in `~/.local/bin` | `orch.cmd` and an `orch` shell script for Git Bash, in `~/.local/bin` |
| Processes | `/proc` | Win32 API through ctypes, 64-bit python only |
| Typed into a pane | `K=v claude ...` | the same line in the pane's own shell: PowerShell (herdr's default), cmd or bash |
| Account N | `claude-acc N`, `~/.claude-N` | `~/.claude-accounts/accN` if it exists (where `claude-accN.cmd` keeps it), else `~/.claude-N`; `claude` starts with its `CLAUDE_CONFIG_DIR` set |
| Settings | `~/.claude/settings.json`, linked by the accounts | merged into `~/.claude` and each `~/.claude-accounts/accN` |

Each command runs python with `-X utf8`, because herdr and the logs speak UTF-8 and Windows defaults to cp1252. The tasks
run under `conhost --headless`, so no window flashes. To remove them: `Unregister-ScheduledTask orch-watchdog`.

Not the same as on Linux:

- `orch usage` and the limit check read `~/.claude/projects` only, so they miss transcripts of a profile in
  `~/.claude-accounts`, which keeps its own `projects` folder. Linux links them.
- The usage capture is a line in your statusline command (see Usage), with `python` for `python3`. The installer leaves
  the statusline alone.
- `$ORCH_NOTIFY_CMD` is split by Windows' rules, and `orch wait --check` runs under cmd. An extensionless
  `~/.claude/handoffs/notify` can't run on Windows: set the variable instead.
- A `claude` installed through npm shows up as `node`, so the hooks don't find it: use the native installer.
- `./install.sh HOST` installs on Linux hosts only.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `HANDOFF_SOFT_TOKENS` | `400000` | Soft notice threshold. Accepts `400k`, `1m`. |
| `HANDOFF_URGENT_TOKENS` | compaction point − 50K | Urgent notice threshold. |
| `CLAUDE_CODE_AUTO_COMPACT_WINDOW` | `633000` | Claude Code's window; it compacts about 33K below it. |

For a per-project override, put the variable in that project's `.claude/settings.local.json` under `env`. For a
quick test, set it inline: `HANDOFF_SOFT_TOKENS=1000 claude …`.

## Runtime files

All under `~/.claude/handoffs/`:

- `<project-path>/<pane>-<started>-<session>/`: one lineage folder, for example
  `home-me-Repo-myapp/w17-p8B-20261026-134442-45643f64/`. The pane part is `local` outside herdr; several
  workers often share one worktree, so lineages are kept apart by pane. The session part is the first 8 characters of
  the session that started it, which also finds its transcript.
  - `handoff.md`: the pending handoff.
  - `decisions.md`: the decision log, and `.decisions.sealed`, its copy as of the last handoff.
  - `gen-NN.md`: consumed handoffs, in order.
  - `in-force.md`: the decisions that still bind, and `.in-force.sealed`, its copy as of the last handoff.
- `state/<session-id>.json`: per-session lineage and stage timestamps (`dir`, `soft`, `urgent`, `stop_*`,
  `respawned`). Files older than 7 days are deleted.
- `takeovers/<pane>.json`: a takeover while it runs, and after it failed, when the watchdog retries it.
- `respawn.log`: takeovers, postponements and failures.
- `agents/<pane>.json`: each herdr agent's latest turn end (session, background tasks, last message, account, pid,
  relaunch flags) and its latest `report`.
- `runs/<orchestrator pane>.json`: an `orch` run (end time, goal, workers, parked workers, questions with their ids,
  options and answers), and `runs/<pane>.seen.json`, the events its waits already reported.
- `accounts.json`: pending account switches, the default account, the spill rule and the account names.
- `usage.json` (latest limits per account, and each session's account), `usage-history.jsonl`, `usage-cache.json`.
- `events.jsonl`: takeovers, failures, nudges, alerts and run changes. `watchdog.json`: the watchdog's memory.
- `archive/` and `<project-path>--<pane>.md`: the flat layout used before 2026-10-26. The hook no longer reads them.

## Checking it works

```bash
uv run --no-project --with pytest pytest -q        # offline tests
uv run --python 3.8 --no-project --with pytest pytest -q  # the oldest Python
# on Windows, the same in PowerShell; tests/conftest.py keeps them out of the real home and lists what it skips
tail ~/.claude/handoffs/respawn.log ~/.claude/handoffs/events.jsonl
systemctl --user list-timers orch-watchdog.timer
orch watchdog --dry-run
sha256sum ~/.claude/hooks/context-handoff.py hooks/context-handoff.py
ssh user@host2 'sha256sum ~/.claude/hooks/context-handoff.py'
jq .env ~/.claude/settings.json
```

Verified on 2026-10-24 in throwaway herdr panes: a named agent on each account was replaced with the same name,
flags, live model, effort and account, and the new agent read its handoff. Live takeovers happened the same day for
a Sonnet worker (`vid-extract`) and for the Opus session that built these hooks. The decision log and lineage folders were
verified live on 2026-10-26 after installing on all three machines: a Sonnet agent in a throwaway pane on account 2
logged two decisions and wrote its handoff, and its replacement got the same lineage through `HANDOFF_LINEAGE`, read
the log and then `gen-01.md`, and found the `## Generation 2` line the hook had added.

Verified on Windows 11 on 2026-11-06 in a throwaway herdr tab with PowerShell: a Haiku agent was replaced with the same
flags, model and effort and read its handoff, the hook found its `orch` MCP server, its `report` reached the status file,
and the watchdog task ran. Not tried live: a second account.

## Known gaps

- Inline env vars other than `CLAUDE_CONFIG_DIR` are not carried over, nor are mid-session `/fast` or
  permission-mode toggles.
- A flag that takes several values (`--add-dir a b`) loses all but the first.
- A hook can't run `/clear` or `/compact`, so outside herdr the user runs `/clear`.
- `herdr agent start` can't take an env prefix, which is why the relaunch uses `herdr pane run`.
- A `claude` started from inside a taken-over agent (for example `claude -p`) inherits `HANDOFF_LINEAGE` and would
  write into the same lineage if it ever reached the threshold.
- A session that was between its notice and its takeover when the new layout was installed gets the notice again
  with the new paths. A pending handoff it wrote in the flat layout stays where it is.
- When the takeover prompt doesn't start the new agent, it is sent a second time, and if the first copy was still in
  the input box the agent gets it twice.
- A `/goal` is carried over only through a herdr takeover, not through `/clear` or compaction.
- The watchdog sees what herdr and the status files show. An orchestrator that answers every prompt but never assigns
  work is reported to the owner after three prompts; it is not stopped.
- `orch` runs on one machine's herdr server. An orchestrator driving workers on another machine (`herdr --machine`)
  isn't covered.

## Why 400K and 600K

Research on long contexts (Chroma's "Context Rot", Du et al. at EMNLP 2025, Anthropic's context-engineering post) shows
quality dropping as context grows, and the common rule of thumb is to reset at 40–60% of the window. On that basis
the first recommendation was a handoff at about 120K and a hard stop at about 200K. The owner chose 400K and 600K
instead, because the current models hold up well at high context and the projects (one in particular) are
large. Limits based on project size were considered and dropped: what fills the context is the task, not the size of
the repo. Per-project overrides cover the exceptions.

## License

MIT, see [LICENSE](LICENSE).
