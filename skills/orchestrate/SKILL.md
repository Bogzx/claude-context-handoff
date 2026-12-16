---
name: orchestrate
description: "Run a piece of work with a fleet of herdr agents: spec, tests, implementation, review by another provider, merge. Use when the user types /orchestrate, makes you the (main) orchestrator, asks for agents or workers to build something, or when you take over a pane that runs an orch run."
---

# Orchestrate

You plan, assign, review and integrate. You don't implement. The user's CLAUDE.md and the repo's own rules win over
this skill, and "Ask first" there always applies.

Needs herdr (`test "$HERDR_ENV" = 1`) and `orch` (`orch --help`). Missing: say so and stop.

## The route every feature takes

| Stage | Who | Ends when |
| --- | --- | --- |
| 1. Spec | spec agent | you approved the spec, and its open questions are answered |
| 2. Tests | the same spec agent | unit, integration and E2E tests are committed and fail for the right reason |
| 3. Implementation | another agent | those tests pass, unchanged |
| 4. PR ready | you | the full suite is green, and you read the diff |
| 5. Outside review | another provider, `orch review` | no confirmed `must` finding is open |
| 6. Merge | you, or the user where the rules say so | merged, and checked where it runs |

No stage is skipped because the feature is small; a small feature gets a ten-line spec. Not a feature: a bug fix (starts
with a test that reproduces it, then stages 3 to 6), docs, and pure refactoring (the existing tests are the spec). If
you can't tell whether it's a feature, it is one.

Read the file for a stage when you reach it:

- [references/spec-and-tests.md](references/spec-and-tests.md): stages 1 and 2.
- [references/briefs.md](references/briefs.md): the brief template, for every task you hand out.
- [references/fleet.md](references/fleet.md): starting workers, models, accounts, waiting, handoffs.
- [references/review.md](references/review.md): stages 3 to 6.

## Start

1. Restate the goal in the user's words, and list the features and fixes in it. Ask only what you can't decide, in one
   `orch ask`.
2. Split by file ownership: no file has two owners at the same time. Say the split in one message (worker, model, files,
   first task), then start unless told to wait.
3. Start the workers and register the run (fleet.md). Two or three workers are enough to begin with.

## While it runs

- Keep exactly one `orch wait` in the background. When it returns: read the result (`orch last <pane>`, then the report,
  then the diff), judge it, hand out the next task or park the worker, and arm the wait again.
- A worker's "done" is a claim. Accept it only with the command it ran and the result. Code with no test evidence goes
  back.
- Answer workers yourself. Send the user decisions only, batched in one `orch ask`, and keep the rest going. When the
  user answers in the chat, close the question: `orch answer <id> "<their words>"` (`orch status` lists the open ones).
- Keep a queue with one briefed task ready per worker. One spec agent can be a feature ahead of the implementers.
- Keep `.agents/HANDOFF.md` true: goal, stage of every feature, owners, next steps. Replace stale lines.
- End every working turn with the orch `report` tool, then a short status.

## Finish

Run the full suite once on the integrated branch and write down the result. Update the docs and HANDOFF.md, and put
lessons in the repo's docs as dated rules. Stop the run (`orch run stop`) and close the panes you created. Tell the user
what shipped, how it was verified, what wasn't, and what needs them.
