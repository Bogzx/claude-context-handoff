# Alerts and answers through Discord

## Problem

Since the phone app went, an alert for the owner is only a popup on the machine's desktop. The owner wants to see it on
the phone and "answer quickly from discord also", "ask questions on the bot about the running orchestrators", and see "to
which orchestrator the command will go when I have multiple going at the same time".

## Behaviour

Every orchestrator run has its own thread in one channel of the owner's private server, named after the project, the machine
and the goal: "webshop / desktop / release 6". Its questions and problems appear there, and what the owner writes there
goes to that orchestrator and no other. In the channel itself, `status` shows every run. It is on when
`ORCH_DISCORD_TOKEN`, `ORCH_DISCORD_USER` and `ORCH_DISCORD_CHANNEL` are in `~/.config/orch/.env`, and does nothing without
them (`ORCH_DISCORD_API` there points the tests to their fake). A notify command that is set (`$ORCH_NOTIFY_CMD` or `~/.claude/handoffs/notify`) still runs too.

## Acceptance criteria

Sending
- AC1. `orch ask` sends one message: machine, pane, the question (at most 600 characters), the options numbered from 1
  with their danger, and the default and its time if there is one.
- AC2. Also sent: `respawn-failed` on the last try or when nothing will retry it, `account-failed`, `respawn-dialog`,
  `orch-missing`, `orch-blocked`, `orch-stopped`, `orch-not-acting` and `test`. Not sent: everything else, such as
  `run-ended`, `spill` and a failure the watchdog will retry.
- AC3. Discord being down, slow or refusing never fails or blocks the command that alerts: 10 seconds at most, and the
  error goes to `events.jsonl` as `discord-failed`, without the token. A poll that keeps failing logs one such event until
  it works again. A send waits for Discord's rate limit, and a run's open question that never got there is sent by a later
  poll, once, up to a day after it was asked.
- AC4. An alert pings the owner and nobody else, whatever its text holds.
- AC5. A run's thread opens with its first alert or at the first poll that sees the run, whichever comes first, so there is
  always one to write in. A takeover keeps it and a new run gets a new one. When the run ends, the thread says that it is
  over and that nobody reads it any more, and is archived. A thread that the owner deleted is opened
  again. An alert from outside a run has a thread too (AC26, AC27): no alert goes to the channel itself.

Outside a run
- AC26. An agent without a run gets a thread named after the agent or its folder, the machine and the pane. It works like a
  run's: answers, bare numbers and messages reach that agent. If a run starts in the pane, its thread is this one, renamed,
  so a question asked just before the start stays with the run. Without one it is closed like a run's an hour after the last
  message in it, once no question in it is open and no message of the last day waits for the agent or its answer.
- AC27. An alert of no agent, such as a script's `orch notify`, or one of a run that has ended since, goes to one thread per machine, "desktop / alerts", which
  stays. Nothing written there reaches an agent, and the bot says so. `orch notify` in an agent's pane goes to that agent's
  thread.

Answering
- AC6. Only messages from the owner's user id count. Everything else is ignored.
- AC7. A Discord reply to a question's message answers that question. A number picks that option and records its label, any
  other text is recorded as written. A bare number in the thread answers the question if exactly one is open there, else
  the bot says which are open.
- AC8. An option with a danger is picked only by its full label (case and the number of spaces don't matter). Its number gets the
  reply "type <label> in full", and the question stays open.
- AC9. Free text on a question that has a dangerous option reaches the agent marked as no approval of that option.
- AC10. A recorded answer gets a check mark. A number or an option's name for a question closed meanwhile gets a reply that
  says so. Any other text in a run's thread goes to the orchestrator as a message (AC14) that names the question and its
  answer, so nothing the owner writes is lost.
- AC11. If the agent can't be prompted now (a dialog, the agents view), the message is tried again at the next looks, and
  the owner is told once that it waits.
- AC12. Each message is handled once, also after a crash or a restart. If a crash leaves it open whether an agent got a
  message, it isn't sent again, and the owner is told to check. A reply of the bot can come twice if the machine stops
  right after posting it and is down for longer than the few minutes Discord remembers a `nonce`.

Asking about the orchestrators
- AC13. `status` in the channel: each machine answers with its active runs: name, state, time left, workers by state, open
  questions and the last report's summary. `status` in a thread: that run, with a line per worker. Both come from orch's own
  files: no agent is interrupted and no tokens are spent. A `status` from hours ago, when nothing read the channel, is not
  answered.
- AC14. Any other text in a thread goes to that orchestrator, marked as the owner's message through Discord: answer it, then
  carry on; it approves no deploy, production write or deletion. The message gets an eyes mark when it is delivered.
- AC15. The orchestrator's last message of the turn that handled it comes back in the thread, at most 1,800 characters. If
  that turn hasn't ended after 15 minutes, the thread says that it is still working, once.
- AC16. Any other text in the channel goes to no agent. The bot says to write in a thread, once even if
  several machines read it (Discord drops a second message with the same `nonce` when `enforce_nonce` is set).
- AC17. A message in the thread of a run that ended goes to no agent. One that the closing poll still finds there gets the
  reply that the run is over.

Machines
- AC18. Each machine reads the channel and the threads of its own runs only, so no message is handled twice.
- AC19. `orch discord poll` makes no request while this machine has no active run, no open question and no open
  thread of an agent without a run. A timer runs it
  every 30 seconds, one at a time.

Reading it on a phone
- AC21. A question or an alert starts with a bold line that says what it is, so the phone's notification does too, and
  its text follows right under it. Blank lines separate the other parts. One line of small grey text ends it: pane,
  machine, how to answer, and the ping, which is there however long the rest is. No shell command: the owner chose this
  layout on 2026-12-16.
- AC22. Each option has its own line, and a dangerous one says that its full name has to be typed. What is shown of a name is
  what has to be typed: Markdown in it is escaped.
- AC23. `status` has a bold line per run, then the goal, the workers, the open questions and the last report, each apart.
- AC24. The orchestrator is asked for a short answer that reads well on a phone, without tables. A table that comes anyway
  is turned into a list, because Discord doesn't render tables. Text that is cut ends with "…", and a code block cut open is
  closed, so it can't swallow what follows.
- AC25. A thread's name holds the goal up to its first comma, bracket, semicolon or full stop, at most 50 characters.

Setting it up
- AC20. Someone who has never seen the repo can set the bot up from `docs/discord.md` alone: creating the bot, its intent and
  permissions, the three settings, a check that names what is missing (`orch discord check`), and how to turn it off.
  Nothing in the repo names this owner's machines, server or ids.

## What the messages look like

A question:

```
**❓ Question**
Merge PR #4 and deploy it?

**1.** Wait
**2.** Deploy it ⚠️ deploy: type the full name

Goes to **Wait** at 18:30 unless you answer.

-# w1:p0 on desktop · reply with a number or your own words · @owner
```

An alert:

```
**⚠️ Takeover waits at a dialog**
trust this folder?

-# w1:p0 on desktop · @owner
```

`status` in a thread:

```
**webshop** on desktop: **working**, 7h59 left
> release 6

**Workers**
- `w1:p1` builder: working

**Open questions**
- Merge PR #4? (`q1a2b3c4d`)

**Last report**
3 of 5 fixes are in
```

In the channel the workers are only counted. Other notices are one or two plain sentences.

## Not included

Buttons, slash commands, starting or stopping runs, writing to a worker directly, more than one owner.

## Design

- `respawn-failed` events say with `final` whether anything will try again (AC2).
- The reply of AC15 is the last text of the turn in the session's transcript that holds the message, as a `user` entry or a
  `queued_command` attachment, up to the next prompt. A `queue-operation` entry only means that the message waits. Each
  delivered message carries its Discord id for this, and the transcript is read from where it ended at the delivery.
- `hooks/orch_discord.py`, standard library only: `send(event)` and `poll()`, over Discord's REST API. Buttons would need
  a connection that is always open. Reading the text of messages in a server needs the bot's Message Content intent.
- Both `emit` functions start the send as a separate process, so AC3 holds by construction.
- `~/.claude/handoffs/discord.json`: the thread of each run, the messages sent for open questions, the messages
  waiting for an agent or its reply, and the last message seen per thread.
- `orch-discord.timer` and its service, installed by `install.sh` next to the watchdog's; a scheduled task each minute on
  Windows.
- Rejected: polling from the watchdog, which runs every 5 minutes, too slow for "quickly"; a webhook, which can't read;
  direct messages with a name in front ("webshop: ..."), where a forgotten name reaches the wrong orchestrator or none.

## Security

Whoever controls the owner's Discord account can answer agents that run without permission prompts. AC6, AC8, AC9 and
AC14 limit that; the owner accepted the rest on 2026-12-16 (typing the option's full name is enough for a deploy). The token
is only read from `.env` and appears in no log, event, error or process argument.

## Tests

Unit and integration tests run against a local fake of Discord's API that records requests; no test reaches Discord.

| AC | Level | Proves |
| --- | --- | --- |
| 1, 2, 4 | unit | the text of each kind, what is not sent, who can be pinged |
| 3 | integration | `orch ask` returns at once and succeeds while the fake hangs or answers 500; no token in the event |
| 5, 17 | integration | one thread per run, kept over a takeover, archived at the end |
| 6 to 10 | integration | another user, a number, a dangerous number, the full label, free text, two open questions |
| 11, 12 | integration | an agent at a dialog, the same message twice, a crash between delivery and the mark |
| 13 | integration | `status` in both places prompts no agent |
| 14, 15, 16 | integration | the right pane of two, the reply of the right turn, the channel |
| 18, 19 | integration | two machines with one fake; no request without a run or question |
| 20 | integration | `orch discord check` with everything right, a wrong token, a missing intent, permission, channel or setting |
| 1, 5, 7, 10 | E2E | `orch ask` as a process, an answer in the fake, `orch discord poll`, the prompt reaches a stub herdr |
| 26, 27 | integration | a thread without a run: named, answered, taken over by a run, closed; the machine's thread |
| 10, 21 to 25 | integration | the layout of each kind, a long text, a table, a name with Markdown, a late reply in own words |
| 13, 14, 15 | E2E | two runs, a message in one thread, the answer in the same thread |

Live, once, with the owner's OK: one test question answered from the phone, and one message to a throwaway
orchestrator.

## Open questions

None for the owner.
