# Spec, then tests

One agent does both: it writes the spec, you approve it, and then it writes the tests. It never implements the feature.
Use a strong model (Opus, effort high): a mistake here is built by everyone after it.

## The spec

`docs/specs/YYYY-MM-DD-<feature>.md`, or where the repo keeps its specs. As short as the feature allows:

1. **Problem**: who needs what, and the user's words, quoted.
2. **Behaviour**: what it does, including errors, empty states, limits and permissions.
3. **Acceptance criteria**: numbered AC1, AC2, ... Each can be checked from outside and has one right answer.
4. **Not included**: what someone could expect but won't get.
5. **Design**: the files and interfaces it touches, data and migrations, and the simpler option that was rejected.
6. **Tests**: a table of AC, level (unit, integration, E2E), test name, and what it proves.
7. **Open questions**, each with a recommendation.

You check that every sentence of the request is in there, that nothing else is, and that an implementer could start
without asking. Big product decisions go to the user, small ones you take and log (SKILL.md, "What to ask the user"). If
the user said to work on your own, decide and log them all, except "Ask first".

## The tests

Written from the acceptance criteria, before any implementation. **Relevant tests only**: each test maps to an AC and
would catch a mistake someone could really make.

- **Unit**: rules, calculations and edge cases of one piece.
- **Integration**: the pieces together, with the real database, queue or API contract. Fake only what is outside the
  repo.
- **E2E**: the main path as a user does it, plus the failure that would hurt most. One to three per feature.

A feature gets all three levels. If one has nothing relevant to prove, the spec says which and why, and you agree to it
or not. Don't write a test to fill a level.

Leave out: tests of the framework, of getters, of mock calls, copies of one case, and tests that repeat the
implementation. Tests are deterministic: no sleeps, no real time, no live network.

## The gate before implementation

The spec agent runs the new tests and reports command and output. Every one fails, and fails because the behaviour is
missing: an assertion, or an import of the module the spec names. A typo, a broken fixture or a missing service is not
the right reason. A test that passes already proves nothing about the feature: it goes, or the spec says it guards
existing behaviour.

Commit the spec and the tests on their own and note the sha as `SPEC_SHA`. From then on:

- Only the spec agent changes these tests, and only when you agree that the test or the spec is wrong. The implementer
  reports it and doesn't work around it.
- The branch is red until the feature is done, so it isn't merged before that. Don't mark the tests skipped or expected
  to fail to make it look green.
