# Running several agents

The details behind the [README](../README.md). "The owner" is the person the agents work for: you.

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
| `account` | a switch is queued, asked, resumed, done or dropped, or the default changes | the agent; null for the default | `account`; `when` (`handoff`, `idle`, `now`); `how` (`handoff`, `resume`) when a switch starts; `reason` (`spill`, `limit`) when the spill rule queued it; `session` after a resume | |
| `account-failed`, `respawn-failed` | a switch or takeover failed | the agent | | yes |
| `respawn-closed` | a takeover ended because its pane was closed; the body names the handoff | the agent | | |
| `respawn` | a takeover started its fresh agent | the agent | | |
| `respawn-dialog` | a takeover's new agent waits at a dialog | the agent | | yes |
| `restore` | after a reboot, agents came back without their account and flags (one event for all of a pass), or herdr refused to give an agent its name back | null; the agent for a name | | for the first |
| `spill` | the spill rule is set, turned off, fires or clears | null | when it fires: `window`, `used`, `since` | when it fires |
| `test` | `orch notify` | the agent whose pane it runs in, or null | | yes |

The alerts for the owner also raise a herdr notification and run the notify command, if there is one:
`$ORCH_NOTIFY_CMD`, else an executable `~/.claude/handoffs/notify`. It is called as `<command> <title> <body>` with
`ORCH_EVENT_KIND` set and the whole event as JSON in `ORCH_EVENT`.
`orch notify <title> <body>` sends a notice that needs no answer, or a test.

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
reading, because by then every agent may have left the account. When the rule ends, the switches it queued that are
still pending are dropped; an agent that is still at its usage limit keeps its switch. A switch the rule queued is also
dropped when its agent is gone: herdr lists other agents but not this one, no claude process runs in the pane, and no
takeover is under way or waiting for a retry there. Switches queued by hand stay.
The trigger is pushed once (kind `spill`). An agent on account 1 whose last turn ended with Claude Code's limit
message ("You've hit your weekly limit · resets ...", an API error `rate_limit` in the transcript) is resumed on
account 2 at the next pass, unless the window that message names has reset since: then the agent stays, and a switch
still pending for that limit is dropped if the rule isn't active. When the reset time is unknown, the limit counts as
still there. An agent that hit another account's limit and was then resumed on account 1 by hand isn't at its limit
either: its process started after the message, and its last turn end was on the other account. An agent that hit
account 2's limit on its first turn there, before any turn end, still counts as at its limit after being resumed on
account 1. The account of each agent is read from its claude process (`CLAUDE_CONFIG_DIR`).
`--spill off` turns the rule off and drops the switches it queued. The rule and whether it has fired show in
`orch account --json` and `orch status --json`.

A takeover starts on the pending switch's account if there is one. Otherwise it stays on the account its agent runs
on, with one exception: while the spill rule is active, an agent on account 1 is taken over on account 2. The default
account (`orch account --default`, 1 unless set) plays no part in a takeover; it is for new agents. Those should start
with `claude-acc $(orch account --for-new) ...`, which gives account 2 while the rule is active and the default account
otherwise. An agent started on account 1 while the rule is active is moved by the watchdog anyway.

The rule's progress shows as `spill` in `orch status --json` (when it fired, `moved` of
`total`). Each agent also gets a `spill` entry:
- `moved_idle` or `moved_limit`, with how (handoff, resume or by hand) and when;
- `waiting`, with what on: working, own job running, writing its handoff, or the next watchdog pass (an agent that came
  back after a reboot shows that too, until it is used);
- `cant_move`, with the error. A resume that failed is not retried until the rule fires again.

An agent found running on the target anyway, because its pane was restarted there or its dialog was answered, counts
as moved by hand.

#### After a reboot

herdr restores each agent with the command the hook reported, so it is back on its account with its flags (see
[After a reboot](handoffs.md#after-a-reboot)). The watchdog does three things at its next pass:

- **Names.** `names.json` has the name of each pane's agent as of the last pass. An agent whose session runs in the same pane in
  a new process, without a name, gets it back. A name that somebody removed or changed while the agent ran is not put
  back. If herdr refuses the name, because another agent has it, that is logged once.
- **Switches wait.** An agent that came back and hasn't ended a turn since is not asked for a handoff and not resumed on
  another account, whether the spill rule or `--when-idle` queued the switch. The switch goes ahead once the agent has been used.
  Otherwise every restored agent is idle at once and the rule asks all of them, which happened twice in December 2026.
  This also holds for a session that somebody resumed by hand.
- **One alert** (kind `restore`) lists the agents that came back with herdr's own command, `claude --resume <session>`, though
  they had another account or flags before. They are left as they are.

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
