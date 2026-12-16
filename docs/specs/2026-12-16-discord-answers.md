# Alerts and answers through Discord

## Problem

Since the phone app went, an alert for the owner is only a popup on the machine's desktop. The owner wants to see it on
the phone and "answer quickly from discord also".

## Behaviour

A bot sends the owner a direct message. Replying to a question's message answers it. It is on when `ORCH_DISCORD_TOKEN`
and `ORCH_DISCORD_USER` are in `~/.config/orch/.env`, and does nothing without them. A notify command that is set
(`$ORCH_NOTIFY_CMD` or `~/.claude/handoffs/notify`) still runs too.

## Acceptance criteria

Sending
- AC1. `orch ask` sends one message: machine, pane, the question (at most 600 characters), the options numbered from 1
  with their danger, the default and its time if there is one, and the `orch answer` line for SSH.
- AC2. Also sent: `respawn-failed` on the last try or when nothing will retry it, `account-failed`, `respawn-dialog`,
  `orch-missing`, `orch-blocked`, `orch-stopped`, `orch-not-acting` and `test`. Not sent: everything else, such as
  `run-ended`, `spill` and a failure the watchdog will retry.
- AC3. Discord being down, slow or refusing never fails or blocks the command that alerts: 10 seconds at most, and the
  error goes to `events.jsonl` as `discord-failed`, without the token.
- AC4. No message can ping anyone or everyone, whatever its text holds.

Answering
- AC5. Only a Discord reply to a question's message counts, and only from the owner's user id. Everything else is ignored.
- AC6. A number picks that option and records its label. Any other text is recorded as written.
- AC7. An option with a danger is picked only by its full label (case and outer spaces don't matter). Its number gets the
  reply "type <label> in full", and the question stays open.
- AC8. Free text on a question that has a dangerous option reaches the agent marked as no approval of that option.
- AC9. A recorded answer gets a check mark on the owner's message. A question closed meanwhile gets a reply that says so.
- AC10. If the asking agent can't be prompted now (a dialog, the agents view), the answer is tried again at the next
  looks, and the owner is told once that it waits.
- AC11. Each reply is handled once, also after a crash or a restart.
- AC12. Two machines share the bot and the owner: each handles only replies to its own messages.
- AC13. `orch discord poll` makes no request when this machine has no open question it sent. A timer runs it every 30
  seconds, one at a time.

## Not included

Buttons, slash commands, starting or steering agents from Discord, sending an agent's output, more than one owner.

## Design

- `hooks/orch_discord.py`, standard library only: `send(event)` and `poll()`, over Discord's REST API. Buttons would need
  a connection that is always open. A bot can read the text of direct messages without a privileged intent.
- Both `emit` functions start the send as a separate process, so AC3 holds by construction.
- `~/.claude/handoffs/discord.json`: the DM channel, the messages sent for open questions, and the last reply seen.
- `orch-discord.timer` and its service, installed by `install.sh` next to the watchdog's; a scheduled task each minute on
  Windows.
- Rejected: polling from the watchdog, which runs every 5 minutes, too slow for "quickly"; a webhook, which can't read.

## Security

Whoever controls the owner's Discord account can answer agents that run without permission prompts. AC5, AC7 and AC8
limit that; the owner accepted the rest on 2026-12-16 (typing the option's full name is enough for a deploy). The token
is only read from `.env` and appears in no log, event, error or process argument.

## Tests

Unit and integration tests run against a local fake of Discord's API that records requests; no test reaches Discord.

| AC | Level | Proves |
| --- | --- | --- |
| 1, 2, 4 | unit | the text of each kind, what is not sent, `allowed_mentions` is empty |
| 3 | integration | `orch ask` returns at once and succeeds while the fake hangs or answers 500; no token in the event |
| 5, 6, 7, 8 | integration | another user, a plain message, a number, a dangerous number, the full label, free text |
| 9, 10, 11 | integration | check mark, closed question, an agent at a dialog, the same reply twice |
| 12, 13 | integration | a reply to another machine's message; no request without open questions |
| 1, 5, 6, 9 | E2E | `orch ask` as a process, a reply in the fake, `orch discord poll`, and the prompt reaches a stub herdr |

Live, once, with the owner's OK: one test question answered from the phone.

## Open questions

None for the owner.
