# Questions that can be answered from a phone

## Problem

In six weeks on one machine, agents asked the owner 44 questions and 21 have a recorded answer: 19 of the 28 with options, 2 of
the 16 without. Nine were longer than the 600 characters Discord shows. Some held two decisions, so a short reply
was ambiguous. Some said "no answer needed" and stayed open for good, and a bare number in Discord counts only while one
question is open. Answers given in the chat were often not recorded. Permissions that had been used up also stayed on the
list of decisions in force.

## Acceptance criteria

- Q1. `orch ask` refuses a question without at least two options. The owner can still answer in their own words.
- Q2. It refuses a text over 600 characters, the most that Discord shows.
- Q3. It refuses a numbered list of questions ("1) ... 2) ..."): one question holds one decision.
- Q4. It refuses "no answer needed" and "heads-up", and names `orch notify`, which sends a notice that stays open nowhere.
- Q5. A refusal says what to do instead, and nothing is recorded or sent.
- Q6. The `report` tool, which ends every working turn of an orchestrator, names the questions that are still open in its run
  and how to close one that was answered in the chat or no longer matters. Workers don't get this.
- Q7. The rules for a handoff say that a permission to do one thing ends when that thing is done.
- Q9. The request for a handoff names the decisions that were already on the list at the last handoff, to be checked for this
  one by one. If there were ten or more and not one has left, the end of the turn is stopped once to have them checked. On
  the list that led to this, about 14 of 40 were over, and the rule alone had not removed them.
- Q8. Questions asked before this change still work: they are shown, answered and sent as before.

## Design

`cmd_ask` checks, so every question an agent sends passes it; `ask()` stays as it is for Q8. The check for several
decisions looks only at numbered lists: anything smarter would refuse good questions.

## Tests

Unit tests for Q1 to Q5, Q7 and Q9, a test of the MCP server for Q6. The existing tests of questions without options cover Q8.
