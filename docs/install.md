# Install, settings and files

The details behind the [README](../README.md).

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

With the Antigravity CLI installed (`agy` on PATH, or `~/.gemini/antigravity-cli`), it also adds a `context-handoff` entry to
`~/.gemini/config/hooks.json` (see [Antigravity CLI](handoffs.md#antigravity-cli)). Run the install again if you add agy later.
For takeovers, install herdr's integration too: `herdr integration install antigravity-cli`.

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
- The usage capture is a line in your statusline command (see [Usage](orch.md#usage)), with `python` for `python3`. The installer leaves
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
