# From implementation to merge

## Accepting the implementation

1. `git diff <SPEC_SHA>..HEAD -- <spec test files>` is empty, or holds only changes the spec agent made with your OK.
2. Read the whole diff against the spec: every AC is there, nothing extra, root causes fixed, only owned files touched.
3. Run the spec's tests yourself, then the full suite, capped and once. For UI, look at screenshots of a production
   build.

The PR is ready when all three hold. The PR body says why, what changed, how it was verified (commands and results) and
what needs a person.

## The outside review

Claude wrote the spec, the tests and the code, so a model from another provider reads the result before the merge:

```bash
orch review --base origin/main --head <branch> --intent docs/specs/<spec>.md --out .agents/reports/<feature>-review.json
```

- It runs `agy` on a strong Gemini model (Neon, high), and `codex` if agy gives no review. `--by` and `--model` pick
  another one; stay off Claude models there, they are the same provider. For a risky change (money, data, security, the
  core of the product) run both, `--by agy` and `--by codex`: they find different bugs. Exit 0: approve. 1: changes wanted. 3: no
  review happened. Run it in the background; it can take minutes.
- For a change with no spec, such as a bug fix, write the intent in a file: the problem, the fix and how to see it.
- It sends the branch's tracked files to that provider. If the user's CLAUDE.md doesn't say that this is fine for their
  repos, ask once. In a shared or client repo ask every time, and never use it where customer data or secrets are in git.
- Exit 3: use a fresh Claude agent that hasn't seen the work, and say in the PR that no other provider reviewed it. Don't
  count an empty answer as a pass.

## Handling findings

The reviewer can be wrong. For each finding, reproduce it or read the code, and write down the verdict: confirmed, wrong
(why), or later (an issue).

- Confirmed `must` and `should` go to the implementer as one brief. Each fix gets a test that fails without it.
- A finding that shows a hole in the spec goes to the spec agent first.
- After fixes to a `must`, review again on the new head. After two rounds, decide what is left yourself.
- The PR body lists who reviewed, on which sha, and what came of each finding.

## Merge

Merge the reviewed sha (`gh pr merge <n> --match-head-commit <sha>`). A commit after the review, other than a clean merge
of main, means another review. Ask the user first where the rules say so: main, anything that deploys. Afterwards, check
it where it runs.
