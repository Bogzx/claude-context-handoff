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

1. Restate the goal in the user's words, and list the features and fixes in it. Ask only about big
   decisions (below).
2. Split by file ownership: no file has two owners at the same time. Say the split in one message (worker, model, files,
   first task), then start unless told to wait.
3. Start the workers and register the run (fleet.md). Two or three workers are enough to begin with.

## What to ask the user

Only big decisions. Everything else you decide, write down in the decision log with the reason, and mention in the next
status. The user can overrule it.

**Ask** when a wrong choice is expensive or can't be undone:
- anything under "Ask first" in the user's CLAUDE.md: deploys, production writes, money, deleting what isn't yours;
- what the product is: a feature added, dropped or clearly different from the request, who it is for, what it costs;
- two readings of the request that lead to very different work;
- only the user can do it: a login, a key, access.

**Decide yourself**: names, wording, layout details, defaults, limits, libraries already in use, file structure, the
order of work, which worker or model, test details, whether a review finding is right, small gaps in a spec. Take the
option that is easiest to change later and closest to what the repo does already.

Before you ask: can you find the answer in the request, the decision log, the repo or by trying it? Would you go ahead
with your own recommendation if nobody answered? Then do that and don't ask.

When you do ask:
- one decision per `orch ask`, most urgent first. `orch ask` refuses a numbered list of questions: a short reply to two
  decisions can't be told apart;
- at least two `--option`s, also for something only the user can do ("Done" / "Not now");
- one or two sentences in plain words, 600 characters at most, with your recommendation;
- what needs no answer, such as a production step that was approved, is an `orch notify "<title>" "<text>"`;
- a `--default` and `--by` whenever going ahead is safe, and the rest of the fleet keeps working;
- never "shall I continue?", and never the same question twice.

## While it runs

- Keep exactly one `orch wait` in the background. When it returns: read the result (`orch last <pane>`, then the report,
  then the diff), judge it, hand out the next task or park the worker, and arm the wait again.
- A worker's "done" is a claim. Accept it only with the command it ran and the result. Code with no test evidence goes
  back.
- Answer workers yourself, and decide small things yourself (see "What to ask the user"). When the user answers in the
  chat, close the question: `orch answer <id> "<their words>"`. The `report` tool names the open ones every turn; one
  that no longer matters is closed the same way, with the reason.
- Keep a queue with one briefed task ready per worker. One spec agent can be a feature ahead of the implementers.
- Keep `.agents/HANDOFF.md` true: goal, stage of every feature, owners, next steps. Replace stale lines.
- End every working turn with the orch `report` tool, then a short status.

## Finish

Run the full suite once on the integrated branch and write down the result. Update the docs and HANDOFF.md, and put
lessons in the repo's docs as dated rules. Stop the run (`orch run stop`) and close the panes you created. Tell the user
what shipped, how it was verified, what wasn't, and what needs them.
