# Repository commit checks before push

Issue: #834
Status: Implemented
Owner: commit validation

## Problem

The chain's local pre-push gates check added-line lint and builder changelog/test-file requirements, but repository-specific quick guards run only in CI. A test-discovery failure can therefore be pushed before the repository's own guard reports it.

## Goal and non-goals

Let a repository configure quick commands that the chain runs in the committed builder and fixer worktree before publishing. Return failed output to the same role once and keep the agent's commits available for correction.

This does not replace required GitHub checks, configure merge-time checks, or discard the work when a check fails.

## What people see

- A successful configured check allows the builder or fixer push to continue.
- A failed or timed-out check is named and its output is included in one follow-up brief for the same role.
- A second failure prevents the push and leaves the commits local for a later attempt.
- An empty command list adds no check step.

## Contract

- `[repo] commit_checks` is an array of non-blank command strings and defaults to empty.
- Each string is split into arguments with shell-style quoting and launched directly in the agent worktree; shell operators are not interpreted.
- Each command has a 300-second timeout. All configured commands run, and each failure includes its command and captured output.
- Builders and fixers run the checks after their normal commit validations and before branch publication.
- After a first failure, the same role receives the diagnostics and can add commits. The chain repeats its normal validations and checks once. A remaining failure blocks publication without deleting commits.

## Scenarios

- If every configured command succeeds, a builder or fixer can continue to its push.
- If one command fails, the same role receives its command and output with its existing commits retained.
- If a command exceeds 300 seconds, it is stopped and its name appears in the log and follow-up brief.
- If no commands are configured, builder and fixer push behavior is unchanged.

## Failure modes

- A command cannot be split or started: record a named failure and return it to the same role.
- A command exits nonzero: capture its output, retry the same role once, and block push if it still fails.
- A command times out: record the command and elapsed limit, retry the same role once, and block push if it still fails.

## Decisions

- Keep the command list at `[repo]` because the commands and paths belong to the target repository.
- Use a fixed 300-second per-command limit so each configured command remains bounded without adding another setting.
- Run commands directly rather than through a shell so the configured string cannot expand operators or substitutions.
- Limit automated feedback to one pass; a persistent failure remains visible and preserves the worktree commits.

## Test plan

- `test_failing_check_reaches_fixer_and_keeps_its_commit_unpushed` checks feedback and retained fixer commits.
- `test_failing_check_reaches_builder_before_it_can_push` checks builder feedback and push prevention.
- `test_passing_check_allows_fixer_push` and `test_empty_check_list_keeps_existing_fixer_push` cover successful and default behavior.
- `test_timed_out_check_is_named_in_log_and_feedback` covers the time limit and command name.
- `test_commit_checks_default_empty_and_rejects_blank_commands` covers setting defaults and validation.

## Docs and changelog fragment

- `README.md` and `docs/OPERATOR.md` document the setting and behavior.
- `changes/834.added.md` records the feature.

## Open questions

None.
