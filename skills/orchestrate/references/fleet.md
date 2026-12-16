# The fleet

## Starting workers

Workers are herdr panes, not the Agent tool. They go in a tab of their own, never in yours:

```bash
herdr tab create --label workers --cwd "$PWD" --no-focus                        # pane: .result.root_pane.pane_id
herdr pane split <worker pane> --direction down --cwd "$PWD" --no-focus         # more panes
herdr agent start <name> --kind claude --pane <pane> -- --dangerously-skip-permissions --model opus --effort high
```

## Talking to workers

```bash
herdr agent list                                             # who runs where, and the status
herdr agent prompt <pane> "Read .agents/briefs/<worker>-<n>.md and do it."
orch last <pane>                                             # the last message; read this first
herdr agent read <pane> --source recent-unwrapped --lines 120   # the screen, when the message isn't enough
herdr agent send-keys <pane> esc                             # stop the turn
herdr pane run <pane> "<command>"                            # a shell pane; read it with `herdr pane read`
```

- Target agents by pane ID, read from the JSON answers, never guessed: names aren't unique.
- Status: `working`; `idle` and `done` (turn over, ready for a prompt); `blocked` (a question or approval is on screen:
  read it before you type, because Enter answers it); `unknown` (not proof of anything).
- Don't prompt a working agent unless the message can't wait. If a prompt seems lost, read the pane before you send it
  again, or the work is done twice.
- Always `--no-focus`, and never close panes you didn't create. Never run bare `herdr`, and never stop its server.
- The rest of the CLI: the `herdr` skill, or `herdr --skill` where it isn't installed.

## Models and shared things

- Opus for specs, implementation and hard reviews; Sonnet for simple or read-only work. Effort high for hard work,
  medium otherwise. Never change a model without saying so.
- Agents that commit in parallel each get a worktree (`git worktree add ../<repo>-<topic> -b <topic>`), removed after the
  merge. One shared tree: you commit, they don't.
- One owner at a time for shared things: the test database, the GPU, a device, a deploy. One heavy job at a time.

## The run

```bash
orch run start --until <end, else +4h> --goal "<the user's words>" --workers <pane>=<name>,...
orch wait                                  # one, in the background; --check '<cmd>' also returns when cmd exits 0
orch last <pane>                           # the last message
orch park <pane> --reason "..." [--until HH:MM]
orch ask "<question>" --option "..." --option "..."
orch run set ... / orch run stop
```

`/clear` a worker before an unrelated task. An idle event with no message is often a context handoff: check
`tail ~/.claude/handoffs/respawn.log` before you prompt again.

## Accounts

`orch account` and `orch usage` show where everyone runs and what is left. Move an agent with
`orch account <pane> <N> --when-idle`. Near a limit, finish the item, then move.

## Your own handoff

When the 400K notice comes: finish the step, write the handoff, stop your `orch wait`, end the turn. The run carries over
and the next agent arms the wait again. Decisions go in the decision log and status in the handoff.
