# Provider billing and fallback

Issue: #77  
Status: Implemented  
Owner: pr-chain maintainers

## Problem
Operators need to move a stage between agent providers as limits and prices change, while preserving a clear record of billing mode and unknown prices.

## Goal and non-goals
Keep the existing stage command configuration working. Add an opt-in provider catalog, command availability check before a stage switch, quota fallback order, and explicit price freshness warnings. The feature makes no model request during a check and adds no service or purchase flow.

## What people see
The board Config page shows provider billing mode, price entries, fallback order, and price freshness. A stage can be assigned to a provider; the board checks the command executable locally before saving. Spend remains an estimate, and unknown values are not treated as free.

## Contract
`providers.json` sits beside `models.json`. Each key maps to an object with `billing` (`subscription` or `per-token`), `command` (`cmd:<name>`), `prices` keyed by model with input/output dollars per million tokens, `price_updated` (`YYYY-MM-DD`), and ordered `fallbacks` provider names. Providers without a catalog entry do not alter existing runs.

## Scenarios
- If a provider has subscription billing and current prices, the board shows the mode and table date.
- If a provider has per-token billing, the board labels it per-token and lets the operator edit prices.
- If a selected provider's command executable is present, the stage value is saved after the check.
- If that executable is missing, the stage value remains unchanged and the board reports the failure.
- If a run reports a quota error, the next unvisited configured fallback is attempted and recorded.
- If a run fails for a non-quota reason, no fallback is attempted.
- If provider prices are missing or older than 30 days, the board warns and leaves the cost unknown.

## Failure modes
- Invalid billing modes are rejected.
- Malformed or negative price values are rejected.
- Missing command names or command executables prevent stage selection.
- Unknown fallback names are rejected.
- Repeated fallback names do not cause an infinite loop.
- Malformed provider JSON loads as an empty catalog; existing command settings continue to work.

## Decisions
- The check confirms local executable availability only. It never invokes a provider or spends quota.
- A 30-day age threshold marks prices as stale.
- Existing profiles and stage values remain valid; a provider selection stores its command reference in the existing models file.

## Test plan
`chain/tests/test_issue_77_providers.py` covers validation, local executable checking, provider save, stage selection, and price warnings with a fake executable.

## Docs and changelog fragment
`docs/OPERATOR.md`; `changes/77.added.md`.

## Open questions
None.
