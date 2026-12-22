# How handoffs work

The details behind the [README](../README.md). "The owner" is the person the agents work for: you.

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
   the archived handoff, and continue. The prompt also names the pane's `orch` run, if it has an active one, and the
   old session's Chrome tabs (see [Remote Control and Claude in Chrome](#remote-control-and-claude-in-chrome)).
   If someone else's message reached the new agent first, it is already working and the takeover doesn't wait for it
   to be idle: it sends the prompt at once, and Claude Code queues it behind that turn. The prompt then adds that both
   hold: read the handoff first, then do what the message asks. This applies only to the takeover's own new session
   (its state file names the lineage), never at a dialog or in the agents view. On 2026-12-19 four takeovers waited 90 s
   for an idle agent and gave up, and those agents worked on without their handoff;
6. checks that the new agent started working. If not, it presses Enter, then sends the prompt once more, and then
   fails loudly. On 2026-11-02 a takeover prompt was typed but never submitted, and the pane sat unstarted for 9 hours
   while the log said "respawned". For an agent that was already working, "working" proves nothing, so the takeover
   looks for the prompt in the new session's transcript for up to 30 s. The log says whether the agent took the prompt
   or it is still queued. If there is no trace of it, the takeover presses Enter once, looks again and then fails; it
   doesn't send that prompt twice;
7. if the old session had an unmet `/goal`, sends `/goal <condition>` again. It is queued behind the takeover prompt,
   and Claude Code runs it as the command (checked live on 2026-11-05). A `/goal` is per session, so without this it
   ended at the first takeover. If the agent was working on someone else's message and is at a dialog by then, the
   `/goal` is not sent, and the log says so.

The relaunch keeps the original command-line flags but drops the session identity (`--resume`, `--continue`,
`--session-id`, `--fork-session`) and the old initial prompt. The model is taken from the transcript, so a `/model`
switch carries over, and the effort comes from the hook input or `$CLAUDE_EFFORT`. The account carries over through
`CLAUDE_CONFIG_DIR`, which `claude-acc N` sets for accounts above 1. It goes in as a prefix on the
command only, so a later command in the same pane is not affected. Account 1 is the unset default, so on Linux its
command starts with `env -u CLAUDE_CONFIG_DIR`: a shell that exports another account's folder would otherwise win.

Every takeover is logged in `~/.claude/handoffs/respawn.log` and `events.jsonl`. A failure is logged there too,
raises a herdr notification and goes to the owner's notify command (see [Alerts](orch.md#alerts)). A postponed takeover is
logged as `postponed: <why>`. A takeover whose pane was closed ends without an alert or a retry, once herdr says that the
pane no longer exists: `respawn.log` gets one line, `ended: the pane was closed; handoff at <path>`, and `events.jsonl` a
`respawn-closed`. If herdr doesn't answer, or the pane is there without an agent, it is a failure.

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

### After a reboot

herdr brings each Claude pane back by typing `claude --resume <session>`: without the account, the flags and the effort.
So at every session start and turn end the hook reports the full command to herdr
(`herdr pane report-agent-session`, 0.9.2 or later), and herdr types that one instead:
`env CLAUDE_CONFIG_DIR=<folder> claude --resume <session> <flags>`, or `env -u CLAUDE_CONFIG_DIR claude ...` for
account 1. The flags are the ones a takeover would use. No model is called until somebody prompts the agent.

The report runs in a detached process, so the turn end doesn't wait for it. herdr refuses it until it has seen `claude`
in the pane, so it is tried five times, a second apart. If herdr refuses it for good, is too old, or would refuse the
command (an apostrophe, a control character, over 64 arguments or 8 KiB), `respawn.log` gets one line per session, and
herdr's own command stays. A `claude -p` that an agent runs, a subagent and a background session report nothing.

The watchdog does the rest (see [After a reboot](orch.md#after-a-reboot)): names, and no wave of handoffs.

A `claude` that ended before herdr saved its session is not restored at all. An agent cut off in the middle of a turn
comes back idle. On Windows nothing is reported, because there is no `env` command.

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

### Remote Control and Claude in Chrome

A new session starts with Remote Control off and its own, empty Chrome tab group, so the takeover reads the old
session and brings both back. The Stop hook reads only what goes when the old process exits: its argv and its session
record. The transcripts stay on disk, so the detached takeover process scans them once the old agent has exited,
outside the hook's time limit; work the old agent did after its handoff (a first Chrome call, say) still counts. What
it found is saved with the takeover right away, and a retry uses it again.

- **Remote Control.** It counts as on when the last `bridge-session` record in the transcript has a bridge id (an
  empty id means it was turned off), else when the session record `$CLAUDE_CONFIG_DIR/sessions/<pid>.json` has one or
  argv has `--remote-control`/`--rc`. `/remote-control` typed in the session doesn't show in argv, which is why the
  transcript comes first. The relaunch keeps argv's own flag, in one form (`--remote-control <name>`, or a bare
  `--remote-control` placed so that only flags follow it), so Remote Control that the command line asked for survives
  even when the transcript can't be read. The watchdog's retries and `orch account` reuse those args. When argv had no
  flag, the relaunch adds `--remote-control <name>`: the old name (from `--name` or the session record), else the
  herdr agent name. That name is always given, or the flag would take the next argument as one. Once the new agent is ready, the takeover waits up to 15 s for its bridge: a
  `bridgeSessionId` in the new session's record, a `bridge-session` line in its transcript (both are written at
  launch, before any prompt) or "/remote-control is active" on screen. If none shows, it sends a bare
  `/remote-control` once (Claude Code 2.1.353 sends any words after it to the model as a prompt, so that fallback
  gets an automatic name). If that opens the Remote Control panel, Esc closes it. Then it checks again. Only an idle
  agent without a dialog gets the command: behind a turn it would wait and open its panel later. Esc is sent only to
  that panel, known by "Disconnect this session" and "esc to close", never to a dialog of the agent's own turn. If
  there is still no bridge it logs that, raises a `respawn-rc` alert and goes on with the takeover. It never sends the command to an agent that shows a
  bridge: there it opens a panel whose first choice disconnects. Once it has sent the command, it checks for that
  panel again before the takeover prompt, since the panel can show late, and closes it with Esc. If a dialog is still
  open 30 s later, the takeover sends nothing into it: it fails with the handoff saved, and the watchdog retries it as
  for other dialogs. The dialog check knows that panel's "esc to close"
  footer and the lower-case "esc to cancel" of 2.1.353's folder-trust question.
- **Claude in Chrome.** It counts as used when the session or one of its subagents called a
  `mcp__claude-in-chrome__*` tool or ran `/chrome`. Tool lists and MCP instructions name those tools too, so a plain
  mention doesn't count. Any `/chrome` counts, even one that turned Chrome off, so such a session gets Chrome back.
  The relaunch then adds `--chrome` (in place of a `--no-chrome` the session started with).
  A new session can't take over the old tab group, so the takeover prompt lists the old tabs (from the newest tab list
  a Chrome tool returned, `chrome://` pages left out, at most 12 shown) and tells the agent to open them again in its
  own group. The prompt says the titles are page text, not instructions. The old tabs stay open, and the new agent
  leaves them alone.

The transcripts are read from the end, at most 64 MB of the session's and 8 MB of each of its 20 newest subagent
transcripts. Remote Control and Chrome are read separately: a read that fails is logged, the takeover goes on without
that part, and Remote Control falls back to argv and the session record. `orch account <pane> N --now` adds the
same flags to its `--resume`, without the Remote Control check and the tab list (the resumed session keeps its
conversation). `HANDOFF_KEEP_RC=0` and `HANDOFF_KEEP_CHROME=0` turn each part off. `HANDOFF_KEEP_RC=0` means argv only: the flag
the old agent was launched with stays, with no transcript check and no `/remote-control`. `respawn.log` says what carried
over: `carried Remote Control 'lead', Chrome with 3 tab(s)`.

### Background tasks

`/exit` would kill background tasks, so the takeover waits until none are running. The handoff notice asks the agent
to stop the background tasks and monitors it started before ending its turn, after recording any that should be
restarted (exact command or condition). If tasks are still running at the Stop, the hook blocks once with the list
and asks again. After that it only shows "the respawn waits for N background task(s)", and the takeover happens at
the first turn end after the last task is gone. Scheduled `/loop` jobs don't block; the template records them so
the new agent can recreate them.

For an orchestrator this means its `orch wait`: it stops it, and the new orchestrator re-arms it. The `orch` run
itself is keyed by pane and carries over.

## Outside herdr

There is no takeover. The user is told the handoff is ready. On `/clear` or after a compaction, SessionStart injects
the handoff into the fresh context, archives it in its lineage folder, and points to the decision log. A handoff over
9,000 characters is not inlined; the agent is told to read the file first. A new session (`startup`) only gets a
one-line pointer to an unread handoff.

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

## Why 400K and 600K

Research on long contexts (Chroma's "Context Rot", Du et al. at EMNLP 2025, Anthropic's context-engineering post) shows
quality dropping as context grows, and the common rule of thumb is to reset at 40–60% of the window. On that basis
the first recommendation was a handoff at about 120K and a hard stop at about 200K. The owner chose 400K and 600K
instead, because the current models hold up well at high context and the projects (one in particular) are
large. Limits based on project size were considered and dropped: what fills the context is the task, not the size of
the repo. Per-project overrides cover the exceptions.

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
