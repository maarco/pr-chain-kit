# Shared machine failure circuit breaker

- Issue: #633
- Status: Implemented
- Owner: pr-chain maintainers

## Problem

A repository setup failure can make several pull requests or issues fail at the same workflow stage. Per-item retries then repeat the same broken operation, consume per-PR run limits, and hide the common cause from the operator.

## Goal and non-goals

Pause one workflow stage after the same machine-caused failure appears on three distinct items within 24 hours. Notify once, retry one item after a delay, and resume waiting items after the stage succeeds. A real review `FAIL` remains an ordinary review result and never contributes to the machine failure count.

The state is local to the configured repository work area. This feature does not add a new configuration setting or change how PR findings and CI failures are routed.

## What people see

`pr-chain status` prints the stage, shared reason, affected items, next retry time, and a `pr-chain retry-stage <key>` command. The board's Problems panel shows the same information and a “Retry one item now” button. The configured `[notify] command` receives one message when the breaker trips.

## Contract

- Machine failure identity is the workflow node and a normalized reason. Item numbers and hexadecimal head identifiers are removed from the reason before comparison.
- Three different PRs or issues with the same identity in a rolling 24-hour window trip the stage. Any completed outcome at that stage clears its failure history; an agent `FAIL` counts as a completed stage.
- The breaker state is written atomically under the repository work directory and protected by a file lock.
- The latest affected item is the probe. It becomes eligible one hour after the breaker trips. A manual retry makes that probe eligible immediately without clearing the breaker.
- While broken, other items park at the affected stage without retry-count increments or stage agent launches. A successful probe clears the breaker; a failed probe remains the only eligible item and waits another hour.
- Agent ledger rows share their claim run ID. Agent runs whose claim ends in `STACK-DOWN`, `ERROR`, or `RECOVERY-RETRY` are excluded from `max_agent_runs_per_pr`.

## Scenarios

- If three different items fail at one stage with the same normalized reason, then the stage pauses and one notification names the stage, reason, and affected items.
- If three items fail with three different reasons, then the stage stays available.
- If one item is waiting behind a broken stage, then it does not launch that stage or consume retries while the breaker is active.
- If the delayed probe completes the stage, including with a real review `FAIL`, then the breaker clears and waiting items resume.
- If the delayed probe fails again, then it remains the only probe and waits another hour; the notification is not sent again.
- If the operator requests a manual retry from status or the board, then the same probe becomes eligible immediately.
- If an agent run ends in a machine-caused state, then its agent ledger rows do not consume the per-PR agent run cap.

## Failure modes

- If the stage failure state is unreadable, the run fails visibly rather than assuming the stage is healthy.
- If the notification command fails, status remains visible and later doctor passes retry the command.
- If a probe process is left in flight for two hours, its lease expires and the same probe can be retried.
- If no notify command is configured, the breaker stays visible in status and the board and the operator can still request a manual retry.
- If an item's saved status is malformed, existing shared checkpoint validation keeps the item parked; the breaker does not clear from an uncertain state.
- If the board retry request is malformed or names a cleared key, the board returns an error and does not alter the breaker.

## Decisions

- The probe uses a fixed one-hour delay because the issue requests a delay but does not need a new operator setting.
- State is local to the configured repository work area to match the local status command, board, and existing doctor notification flow.
- A successful stage result clears the failure streak even when the reviewed change itself fails; the machinery completed the review correctly.

## Test plan

`chain/tests/test_issue_633_stage_breaks.py` drives the flow engine with three items sharing a normalized reason, distinct reasons, a successful probe, ordinary review failures, and agent run ledger rows. `tests/issue-633-stage-break.mjs` stages the broken-stage board state without a model provider and saves a screenshot.

## Docs and changelog fragment

- `docs/OPERATOR.md` documents the breaker and manual retry commands.
- `changes/633.added.md` describes the shared stage pause and retry.

## Open questions

None.
