# claude-context-handoff

Long Claude Code sessions fill their context, and then auto-compaction replaces the conversation with a summary. These
hooks do something else: before that happens, the agent writes down where the work stands, and a fresh agent takes over.

1. At 400K tokens the agent is asked for a handoff at its next stopping point.
2. It writes one: the goal, what is done, what is next, and what to check first.
3. A new agent starts in the same pane, reads the handoff and goes on. It keeps the name, model, flags and account.

The automatic takeover needs [herdr](https://herdr.dev), a terminal workspace manager for agents. Without it, you type
`/clear` and the fresh context starts from the handoff.

Your decisions are kept in a separate log that every later agent reads. If an agent drops one of your rules, a hook makes it
say why or put it back.

## Does it help?

Measured on the author's own work, mostly Opus and Sonnet on large repos. Yours will differ.

- Cost: about 19% less over 161 takeovers ($3,269 instead of an estimated $4,024, at API list prices).
- Time: the handoff takes 1.7 minutes to write (median), and the new agent is working 15 seconds later.
- Reliability: 7 of about 1,200 takeovers failed. Failed ones are now retried.
- Lost context: no significant loss in 26 takeovers reviewed in depth, and a few small slips.

The estimate assumes the same agents had gone on and compacted at 566K. Other assumptions give 18 to 21%. The
[full numbers](docs/handoffs.md#what-it-changed-in-numbers) say how each was measured.

## Quick start

You need Claude Code, Python 3.8 or newer and git, on Linux or Windows.

```bash
git clone https://github.com/Bogzx/claude-context-handoff.git
cd claude-context-handoff
./install.sh        # on Windows, run it from Git Bash
```

Sessions you start from now on have it. To watch a takeover right away, start Claude in a herdr pane with a tiny threshold
and give it a small task:

```bash
HANDOFF_SOFT_TOKENS=1000 claude
```

The agent writes its handoff and ends its turn, and a few seconds later a new one goes on. The files are in
`~/.claude/handoffs/`.

If your model's window is 200K, the default thresholds never fire. Set lower ones under `env` in `~/.claude/settings.json`:

```json
"HANDOFF_SOFT_TOKENS": "110k",
"HANDOFF_URGENT_TOKENS": "140k"
```

To remove everything but your handoffs and logs, run `./uninstall.sh` (on Windows, see [uninstall](docs/install.md#uninstall)).

## Antigravity CLI

If Google's `agy` is installed, the installer sets up the same handoffs and takeovers for it
([what differs](docs/handoffs.md#antigravity-cli)).

## Optional: several agents at once

These need herdr.

`/orchestrate <goal>` is a skill that makes one agent run a team. For each feature, one agent writes the spec and the tests,
another writes the code, and a model from another provider reviews it before the merge.

`orch` is the command behind it. It tells the orchestrator when a worker is done or stuck, and a watchdog wakes an
orchestrator that stalls.

The commands you are most likely to type yourself:

| Command | What it does |
| --- | --- |
| `orch status` | shows the agents of a run and the open questions |
| `orch answer <id> "<text>"` | answers a question an agent asked you |
| `orch review --intent <spec>` | has another provider's model review a branch |

## Optional: Discord

A bot sends the agents' questions and problems to your phone, and you answer there. Each run has its own thread, so you
always know which orchestrator you are writing to. A question looks like this:

> **❓ Question**<br>
> Merge the login fix and deploy it?
>
> **1.** Wait<br>
> **2.** Deploy it ⚠️ deploy: type the full name

Reply `1`, or write your own words. Anything else you write in a thread goes to that orchestrator, and `status` shows what
it is doing. An option that deploys, touches production or deletes is only picked by typing its full name.

[Setting up the bot](docs/discord.md) takes about five minutes.

## What leaves your machine

Nothing that Claude Code doesn't send already, unless you turn on Discord (the questions, alerts and answers) or use
`orch review` (the code goes to the reviewer's provider).

## More

- [How handoffs work](docs/handoffs.md): thresholds, takeovers and their retries, the decision log, known gaps
- [Running several agents](docs/orch.md): the workflow, every `orch` command, alerts, accounts, usage
- [Discord](docs/discord.md): setup and what you can write
- [Install, settings and files](docs/install.md): other machines, Windows, uninstall, configuration

MIT license, see [LICENSE](LICENSE).
