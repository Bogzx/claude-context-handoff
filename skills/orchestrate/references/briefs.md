# Briefs

One file per task, `.agents/briefs/<worker>-<n>.md`, sent as "Read <file> and do it." Long prompts typed into a pane get
garbled. The worker knows nothing but the brief, so give paths, not retellings.

```markdown
# <worker>-<n>: <the result, in one line>

Use the `worker` skill first; its rules apply.

## Mission
<what and why; the user's words, quoted, where they matter>

## Read first
<spec path and SPEC_SHA; files with line numbers; the earlier report>

## Your files
<the only files you may change>
Not yours: <files with another owner, and who>

## Do
1. <step, with what counts as done>

## Verify
<exact commands to run, and what they should show>

## Report
`.agents/reports/<worker>-<n>.md`. Commit: <yes, on branch X / no>
```

Extra lines by role:

- **Spec agent**: the request verbatim; "Write the spec and stop. Write the tests after I approve it. You don't
  implement this feature." Include the path of spec-and-tests.md, next to this file.
- **Implementer**: "The tests in <files> at SPEC_SHA are the target. Don't change them, skip them or special-case them.
  If one is wrong, stop and tell me which and why. Add unit tests for code paths they don't reach." It is never the
  agent that wrote the spec.
- **Fixer after a review**: the confirmed findings with your verdict on each, not the raw report. Each fix gets a test
  that fails without it.

Before you send it: no file is also in another active brief, and the verify commands exist.
