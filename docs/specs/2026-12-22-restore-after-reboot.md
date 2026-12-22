# After a reboot an agent comes back as it was

Status: approved and implemented 2026-12-22. Checked against herdr 0.9.5 with `tests/live_restore.py`; not yet seen in a real reboot.

## Problem

The owner wants agents to stay on the account they were on (2026-12-22). A reboot breaks that. herdr restores each Claude
pane by typing `claude --resume <session id>` into a new shell: no account, no flags, no effort. It also drops a name
that was given with `herdr agent rename`, which is how takeovers name their agents.

What two boots of one machine did (2026-12-20 22:50 and 2026-12-21 10:12), from the logs:

| | Before | After |
| --- | --- | --- |
| Account | 2 | 1 |
| `--dangerously-skip-permissions` | in the last logged start of all 10 agents that have one | in none |
| Effort `high` | 6 of those 10 | none, all `medium` |
| Name | 5 of those 10 | none |

The spill rule 1 → 2 was active, so the first watchdog pass found them all on account 1. It asked 10 idle agents for a
handoff within 12 seconds at the first boot, and 10 within 3 seconds at the second. Each request makes the agent read its
whole context again, also when its work was finished.

The five takeovers that "failed" at the second boot had another cause. herdr's log shows 20 panes being closed between
10:15:46 and 10:16:06, while the takeovers ran; the five report no agent in their pane. The requests started work in panes that
somebody was closing.

## What herdr offers

herdr 0.9.2 and later lets an agent report the command that resumes it:
`herdr pane report-agent-session <pane> --source <id> --agent claude --seq <n> -- <command>`. It saves the command with the
pane and at a restart types it instead of `claude --resume <id>`. From the documentation and source of 0.9.5:

- The reporter doesn't have to be herdr's own integration. For Claude, it is accepted while herdr sees a `claude`
  process in the pane, and else refused with `resume_not_accepted`.
- The command is dropped when that process exits. A session change inside the process (`/clear`, `/resume`) doesn't drop it.
- The first word must be a plain command name. No argument may hold an apostrophe or a control character. At most 64
  arguments and 8 KiB.
- A report whose `--seq` is not higher than the last one is ignored.
- Panes are resumed once a client is attached, 100 ms apart, not at boot itself.
- A name survives a restart only for an agent started with `herdr agent start`.

No setting changes the default command. `tests/live_restore.py` confirmed all of this on 2026-12-22 with a stand-in `claude`: the
saved command is typed once, with its flags and `CLAUDE_CONFIG_DIR`, also at a second restart with no new report between.
A report sent as soon as `claude` starts is refused; 0.4 s later it was accepted.

## Behaviour

1. **Account, flags, model and effort.** Our hook reports the full resume command to herdr when a session starts and at every
   turn end. herdr then brings the agent back with it. No model call is made until somebody prompts the agent.
2. **Name.** The watchdog remembers the name of each agent and gives it back when the same session runs in the same pane in a
   new process, without a name.
3. **Spill rule.** An agent that came back and hasn't ended a turn since is not asked for a handoff and not resumed
   elsewhere. Its switch stays queued. Once it is used, its turn end carries the switch out, as today.
4. **When it doesn't work.** The agent stays as herdr started it, and one alert lists the agents that came back differently.
   Nothing restarts or moves them.

### Which agents this touches

Nothing has to recognise a restored agent in order to restore it: herdr runs the reported command only in a pane it restores. An
agent that somebody starts or resumes by hand never gets it. The other parts use the status file `agents/<pane>.json`, which
keeps the session, pid, account and flags of the last turn end or fresh start:

- **Came back, not used yet** (rule 3): the record is of the session in the pane, a `claude` runs there, and it is not the recorded process, which is gone. This also holds for
  a session resumed by hand, where waiting for its first turn is right too.
- **Came back differently** (rule 4): the same, and the running command is exactly `claude --resume <id>` without
  `CLAUDE_CONFIG_DIR`, as herdr types it by default, while the record has another account or any flags. A person who
  types exactly that gets the same alert, which changes nothing.

### Cost

An agent nobody prompts costs nothing. The first prompt after a restart reads the whole context again, on whichever
account; nothing here adds to that. A turn end gets one short background call to herdr.

## Acceptance criteria

**Resume command**

- AC1. At a turn end in a herdr pane, the hook reports `env CLAUDE_CONFIG_DIR=<dir> claude --resume <session> <flags>` for
  an agent on account 2 or higher, and `env -u CLAUDE_CONFIG_DIR claude --resume <session> <flags>` for account 1. The flags
  are those a takeover would use (`relaunch` in the status file): live model, live effort, no old `--resume` or initial prompt.
- AC2. `--dangerously-skip-permissions` is in the command only if the agent runs with it.
- AC3. The same report is made at session start for every source: `startup`, `resume`, `clear`, `compact` and `fork`. After
  `/clear` the command names the new session.
- AC4. For `resume` and `fork` the hook does nothing else: the status file and the lineage state stay unchanged.
- AC5. The report runs detached, so the hook doesn't wait for it. On `resume_not_accepted` it tries again, five times in all, one
  second apart, always with the `--seq` of the moment the hook ran, so a late report can't replace a newer one.
- AC6. Subagents, background sessions, and a `claude` started from inside another one's turn (`claude -p`) report nothing. The last
  one is known by a second `claude` among its ancestors with the same `HERDR_PANE_ID`.
- AC7. A command that herdr would refuse (apostrophe, control character, more than 64 arguments or 8 KiB) isn't sent. This, an older
  herdr, or any other refusal is one line in `respawn.log` per session, and never an error for the agent.

**Name**

- AC8. After a restart, an agent that had a name and whose session runs in the same pane without one has it again after the next
  watchdog pass.
- AC9. A name that somebody removed or changed while the process ran is not put back.
- AC10. If herdr refuses the name (another agent has it), that is logged once and not tried again.

**Spill rule**

- AC11. With the rule active, ten idle agents on its `from` account that came back and haven't ended a turn since: no handoff
  is requested and none is resumed, at this and at later passes. Their switches are queued with the reason `spill`.
- AC12. When such an agent ends a turn, its switch goes ahead as today.
- AC13. A switch queued by hand (`orch account <pane> N --when-idle`) waits in the same way.
- AC14. Agents whose recorded process still runs, and agents with no record for their session, are treated as today.

**Failure**

- AC15. An agent that came back differently is left alone. One alert (kind `restore`) names all such agents found in a pass, with
  the account and flags they had and have. The same process is never reported twice.
- AC16. `orch watchdog --dry-run` prints what AC8 and AC15 would do and changes nothing.

## Not included

- Restoring the work of an agent that was cut off in the middle of a turn. It comes back idle, as today.
- A permission mode switched with shift+tab. Takeovers don't carry it either.
- Moving an agent that came back differently. `orch account <pane> N --now` refuses until it has ended a turn.
- Agents other than Claude Code, and agents outside herdr.
- Windows, where there is no `env` command: herdr's default stays, and nothing is reported.
- Limiting how many handoffs the rule asks for when it fires in normal use (open question 2).
- Takeovers whose pane is closed by the user: they still alert as failed (open question 3).

## Design

- `hooks/context-handoff.py`, called by the tests under these names:
  - `resume_command(session, config, relaunch)`: the command as a list; `config` is the agent's `CLAUDE_CONFIG_DIR` or None.
    None on Windows.
  - `resume_refused(command)`: why herdr would refuse it, or None.
  - `--report-resume <json>` → `report_resume(job)`, with `pane`, `session`, `seq` and `command` in the job. It sends the report with the
    retries of AC5. `main()` starts it through `orch_os.spawn_detached`, after everything else a turn end does.
    Source id: `context-handoff`.
- `hooks/context-handoff-install.py`: the SessionStart matcher becomes `^(startup|resume|clear|compact|fork)$`. Today
  the installer skips a hook that is already in `settings.json`; it has to update the old matcher. Each machine needs one
  `install.sh` run. A running agent is covered from its next turn end.
- `hooks/orch.py`: `came_back(pane, agent, claudes)`: the status record if the agent came back and wasn't used yet, else None.
  The pid in `claudes` differs from the recorded one, and `claude_of` says that the recorded one is gone: `claudes` can also
  hold a nested `claude`. Used by `idle_switches`. A pass over names and differences runs before `retry_takeovers`, so a takeover copies the right name.
- New file `names.json`: pane → session, pid, name. A pane without an agent keeps its entry: herdr brings agents back only once a
  client is attached. The processes already reported for AC15 are kept there too.
- Docs: `docs/handoffs.md`, `docs/orch.md` (Accounts, event kinds) and the file list in `docs/install.md`.

Rejected:

- **The watchdog restarts restored agents with the right account and flags.** It needs no herdr feature, but it has to guess which
  agents herdr restored, restarts up to ten Claude processes one after another, and types into panes a person may be using.
  herdr has already started them wrongly by then.
- **A `claude` wrapper on `PATH` that adds account and flags.** It would also change every session started by hand.
- **`claude-acc N --resume`.** It adds `--dangerously-skip-permissions` always, so it breaks AC2.
- **`resume_agents_on_restore = false` and our own restore.** More code for what herdr does well.

## What can't be checked here

Most of it needs no reboot: `tests/live_restore.py` stops and starts a herdr session of its own, which is its own server, with a
stand-in `claude` that writes down its arguments and environment. No model is called and the normal session isn't touched.

**A `claude` that ends before herdr saves is not restored at all**, with or without this feature. herdr drops the reported
command and the session id when the process exits, so it has nothing left to resume. In the live check, an agent that ended
0.5 s or 2 s before the server stopped was never restored. One that ended at the same moment was restored in two runs of three.

Only a real reboot shows who is first when the machine goes down. herdr asks systemd-logind for a short delay to save, and the
session ids survived both boots, so the command should too. After the next reboot the owner makes for another reason, check `ps` for account and flags, the
names in `herdr agent list`, and `events.jsonl` for `restore`.

## Tests

| AC | Level | Test | Proves |
| --- | --- | --- | --- |
| 1, 2 | unit | `test_the_resume_command_has_the_account_and_flags` (accounts 1 and 2, with and without skip-permissions) | the exact command; none on Windows |
| 7 | unit, integration | `test_what_herdr_refuses_is_known`, `test_a_command_herdr_would_refuse_is_not_sent` | the limits; one log line per session |
| 1, 5 | integration, herdr stub | `test_a_turn_end_reports_the_resume_command` | the hook, the detached process and the call |
| 5, 7 | integration, herdr stub | `test_a_report_that_comes_too_early_is_tried_again_with_its_first_seq`, `test_a_report_that_fails_is_one_log_line` | the retry, without real waiting |
| 3, 4 | integration | `test_every_session_start_reports_the_new_session`, `test_a_resumed_session_only_reports` | `/clear` names the new session; the status file stays |
| 6 | integration | `test_a_claude_inside_another_ones_turn_reports_nothing`, `test_a_background_session_and_a_subagent_report_nothing` | the main session isn't replaced |
| 3 | integration | `test_the_installer_sets_the_wider_matcher` | an old install is updated |
| 8, 9, 10 | integration, fake fleet | `test_a_name_comes_back_with_its_session`, `test_a_name_somebody_changed_is_not_put_back`, `test_a_name_herdr_refuses_is_logged_once` | names |
| 11, 12, 13, 14 | integration, fake fleet | `test_a_boot_starts_no_wave_of_handoffs`, `test_a_switch_waits_for_the_first_turn_of_an_agent_that_came_back`, `test_an_agent_that_did_not_come_back_is_switched_as_before` (guards today's behaviour, passes already) | the rule waits, then works |
| 15, 16 | integration, fake fleet | `test_agents_that_came_back_differently_are_reported_once`, `test_an_agent_that_came_back_as_it_was_is_not_reported`, `test_a_dry_run_restores_and_reports_nothing` | the alert, and no action |
| 1, 2, 3, 8 | E2E, by hand | `tests/live_restore.py hook`: a real herdr in its own named session, our hook and watchdog, a stand-in `claude` | the whole way: report, restart, same account, flags and name |
| | E2E, by hand | `tests/live_restore.py herdr` | what this design needs from herdr; passes already |

pytest doesn't collect the E2E script, because it needs herdr installed. It is run before the merge and its output goes in the PR.

AC4 changes one existing test: `test_context_tokens_are_recorded_at_session_start_and_during_the_turn` sent the source `resume`,
which the installed matcher never let through. It now sends `startup`.

## Open questions

Decided 2026-12-22: 1 yes, 2 no cap here, 3 yes but separately, 4 only report.

1. **May the E2E script start and stop its own named herdr session?** Recommendation: yes. The brief says not to stop herdr;
   this is another server with its own socket, stopped by name. The design depends on what it shows, so run it before
   anything is implemented.
2. **Should the rule also ask only a few agents at a time when it fires in normal use?** Recommendation: not here. It is the same
   kind of wave, but those agents are in use, and the owner has not asked for it.
3. **Should a takeover whose pane is closed end quietly?** Recommendation: yes, as a small separate fix. Five alerts for panes
   somebody closed on purpose are noise.
4. **Should an agent that came back differently be repaired?** Recommendation: only report it at first. With the resume command
   in place this should be rare, and the alerts will show whether it is.
