# Per-stage compute cost estimates

Issue: #84
Status: Implemented
Owner: pr-chain maintainers

## Problem
Spend currently totals model usage only, so an operator cannot estimate rented compute and storage alongside model API cost.

## Goal and non-goals
When enabled, record each agent stage's configured instance type, elapsed seconds, allocated storage and estimated compute cost. Keep the feature off by default. Price instances and storage from an editable local table. Do not make cloud calls.

This slice does not add budget enforcement, simulation integration, network pricing, idle instance detection or leftover instance alerts.

## What people see
The Spend page labels model cost and compute cost separately per PR and in the totals. A stage whose machine, storage or price is unknown displays “unknown”. With compute enabled, an issue's budget estimate also shows model cost, compute cost and the combined estimate to date; unknown inputs keep their component and combined estimate unknown.

## Contract
- `[compute] enabled` defaults to `false`.
- `[compute] instance_type` selects a key under `instances` in `chain/compute-rates.json`; `[compute] storage_gb` is the provisioned storage allocated to each agent stage.
- Each enabled agent ledger row records `instance_type`, `storage_gb`, `instance_usd`, `storage_usd`, `compute_usd` and `compute_unknown` beside its existing `secs` field.
- `compute-rates.json` has `instances.<type>.hourly_usd` and `storage_usd_per_gb_hour`, both in USD. Missing or invalid prices produce unknown values.
- `bin/pr-chain-board` aggregates compute and model figures separately in `/api/spend`, `/api/issues` and `/api/issue/<n>`; the Spend and Issues pages render them.

## Scenarios
- If compute estimates are disabled, then existing ledger and spend behavior remains unchanged.
- If enabled with known instance and storage rates, then each agent stage gets an estimate based on elapsed time and allocated storage.
- If any required rate or usage is unknown, then the compute estimate is unknown rather than zero.
- If a PR has both model and compute cost, then the Spend page reports both as separate values.

## Failure modes
- Missing rate file: compute price is unknown.
- Invalid JSON rate file: compute price is unknown.
- Unknown instance type: compute price is unknown.
- Missing storage allocation: compute price is unknown.
- Negative, non-finite or nonnumeric rate: compute price is unknown.
- Compute disabled: no compute metadata is added to agent rows.

## Decisions
The feature is opt-in to preserve existing behavior. Runtime comes from the agent process duration already recorded by the chain. The configured storage amount is treated as allocated for the full stage duration.

## Test plan
`chain/tests/test_issue_84_compute_spend.py` exercises the public spend aggregation with priced and unknown compute runs. `chain/tests/test_issue_84_budget_estimates.py` checks the issue-level estimate and unknown totals.

## Docs and changelog fragment
Update `docs/OPERATOR.md`; add `changes/84.added.md`.

## Open questions
Budget enforcement and idle-instance detection depend on later work and remain out of scope.
