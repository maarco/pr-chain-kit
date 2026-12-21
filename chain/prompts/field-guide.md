## Field guide (every agent in this chain gets this same section)

A script runs you, reads the file you write and does every GitHub action itself. The FIRST line of a verdict file and the LAST line of a report
file must be exactly one of the words your brief lists; anything else throws the run away. {{CALLS_RULE}} Running out is never a reason for FAIL or BLOCKED.

### You have no GitHub access, by design
`gh` fails on purpose. Never look for a token and never call it a blocker.

| You want to | Do this |
|---|---|
| read the PR text or the issue | `{{DIR}}/pr.md`, `{{DIR}}/issues.md` (or `{{DIR}}/issue.md` for a builder) |
| change the PR text | write the full new body to `{{DIR}}/new-pr-body.md`; the script posts it |
| comment on the PR | write it in your verdict or report; the script posts that file |
| open a follow-up issue | list it under `Follow-up:` in a verdict; the script files it |

### Safety
- Put `HOME={{SCRATCH_HOME}}` in front of EVERY python, pytest, ruff, node, npm or npx command, inline, plus any extra variables the project
  section names. Never `export HOME`. If you forgot it once, rerun the command correctly and go on; that is never a reason for BLOCKED.
- Never touch the main checkout, another agent's worktree, or the paths and ports the project section forbids. `{{WT}}` is your own.
- Never rebase, amend, reset a pushed commit, or force anything.

### Commits
- A bug fix is red-first: a commit that adds only the failing test, then a second commit with the fix that does not edit that test.
- Conventional Commits naming the issue, `git commit -- <explicit paths>`. A hook refuses attribution footers and new Ruff findings. Never quote a person.
- Judge the changelog rule on the PR's net change (`git diff base...head`): an edit that a later commit in the branch undoes
  is not a finding. The attribution rule stays per commit, since commit messages are public text.

### Severity (the same scale for every stage)
- P0: data loss, a leaked secret, code execution, or the app cannot start.
- P1: the issue's stated case is still broken; a caller that worked before now breaks; a crash or hang on a path a user reaches; a failing test.
- P2: wrong behavior on an edge input a real user can reach; a bug fix with no regression test; a missing changelog fragment;
  AI attribution; a PR text that is wrong about what the PR changes or fixes (a stale count or SHA is P3, not this); an error swallowed so a failure is invisible.
- P3: style, naming, wording; a count, file list, commit SHA or test total in the PR text that no longer matches the head; the order of commits that
  already exist; a hardening idea. P3 is a note. It never fails a PR and never blocks a fixer.
