# Model and effort comparison runs

Issue: #74
Status: Implemented
Owner: pr-chain maintainers

## Problem
There is no local way to run one issue with multiple model and effort commands and inspect their cost and outcomes side by side.

## Goal and non-goals
The first slice runs one issue brief through two or more configured commands on separate local branches, limits each provider invocation, and prints and saves a comparison. Runs do not publish or merge. Collecting test and review results and feeding comparisons into size estimates are outside this slice.

## What people see
`pr-chain compare <issue> --brief <file> --command <name> --command <name> [--spend-limit USD]` prints the command, model, effort, reported cost and tokens, elapsed time, rounds, tests, review, and process result. Test and review cells say `not run` in this slice. It also prints the retained local branches and worktrees.

## Contract
Commands come from the configured `commands.json` beside the configured models file. Names end in `-low`, `-medium`, `-high`, or `-max` and must contain a `<brief.md>` slot. Claude command lines receive `--max-budget-usd`; Codex commands are rejected because its CLI has no supported per-run spend-cap option. The default cap is $5 per run. Runs start from the clean local checkout's `HEAD`; branches use `compare/issue-<issue>-...`. Logs and `results.json` live under the configured work directory's `comparisons/` folder. No GitHub operation is part of this command.

The result parser skips valid JSON lines whose top-level value is not an object. If no result object is found, reported cost and token metrics are unknown. A reported zero token count is saved and displayed as zero; an absent token count remains unknown.

## Scenarios
- If fewer than two distinct commands are supplied, the command exits with an input error and starts no worktrees.
- If the source checkout is dirty, the command refuses to start, so comparison runs share a known base.
- If two commands are supplied, each gets a separate worktree and branch from the same base commit.
- If a provider reports cost above the per-run cap, that row is marked `over limit`; provider budget flags stop supported runs at the cap.
- If a command invokes Codex, it is rejected before any worktree is created because Codex cannot enforce the required per-run spend cap.
- If a command exits unsuccessfully, its row records the exit code and its output remains available for inspection.
- If model usage is missing from the command output, cost and token values display as `unknown` rather than zero.

## Failure modes
- Missing brief: exits before creating a worktree.
- A command file whose JSON root is not an object: reports that the file must contain a JSON object before creating a worktree.
- Unknown command name: reports the missing name before creating a worktree.
- Missing budget-capable provider invocation, including Codex: rejects the command rather than running without a spend limit.
- Invalid effort suffix: exits before creating a worktree.
- Git worktree creation failure: stops with Git's error; any prior run's worktree is retained.
- Provider process failure: records its nonzero exit and continues with remaining runs.
- Missing usage result record: retains logs and records unknown cost and tokens.

## Decisions
- The comparison base is the local `HEAD`, which makes the command independent of GitHub and does not fetch or publish.
- Branches and worktrees stay available after a run so maintainers can inspect the source changes.
- The Claude CLI enforces each supported run's spend limit; the saved record also flags a reported total that exceeds that limit.
- The first slice records process outcome; test and review stages remain future work.

## Test plan
`chain/tests/test_compare_runs.py` uses a temporary Git repository and fake provider executable to check budget flags, independent branches, saved model and effort metadata, and usage reporting. No model provider is contacted.

## Docs and changelog fragment
Operator command usage is in `docs/OPERATOR.md`; `changes/74.added.md` records the feature.

## Open questions
None.
