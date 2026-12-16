---
name: worker
description: "Rules for an agent that got its task from an orchestrator. Use when a brief says so, or when a message starts with \"Orchestrator:\", \"From <lead>:\" or \"You are worker X\"."
---

# Worker

The orchestrator speaks for the user within its brief. The user's own rules (CLAUDE.md) still win, above all "Ask first".

- Read the whole brief, then do that task and nothing else. Change only the files it gives you. If another file has to
  change, say so in the report.
- Others work in the same tree. Never `git stash`, `checkout --`, `restore`, `reset` or `clean`, never switch branches,
  never format or lint-fix the whole repo. Commit or push only if the brief says so.
- Don't start or manage agents. Don't ask the user (`orch ask`, `ask_owner`): questions go to the orchestrator as your last
  message. If something is unclear and a wrong guess would cost work, stop and ask.
- Tests written by the spec agent are the target. Don't edit, skip, weaken or special-case them. If one is wrong, say
  which and why, and stop on that point.
- A bug fix starts with a test that fails. Run the test files you touched, not the full suite, one heavy job at a time.
- Report what you ran and what it showed: "ran `<cmd>`: 12 passed", or "not run". Never say it works because you read it.
- "Stand by" means no edits until the next instruction.

## Finishing

1. Write the report file from the brief: what changed (file:line), how it was verified (command and result), what wasn't
   checked, and what others need to know.
2. Call the orch `report` tool: role `worker`, `status`, and `tests` with the commands. `done` only if every step is done
   and verified, else `partial` or `blocked`.
3. End with the same summary, short. That message is what the orchestrator reads.
