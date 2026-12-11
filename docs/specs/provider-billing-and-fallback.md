# Provider billing and fallback

Issue: #77
Status: Implemented
Owner: pr-chain maintainers

## Problem
Operators need to move a stage between agent providers as limits and prices change, while preserving a clear record of billing mode and unknown prices.

## Goal and non-goals
Keep the existing stage command configuration working. Add an opt-in provider catalog, a local CLI check before a stage switch, quota fallback order, and explicit price freshness warnings. The feature makes no model request during a check and adds no service or purchase flow.

## What people see
The board Config page shows provider billing mode, price entries, fallback order, and price freshness. A stage can be assigned to a provider; the board checks the configured CLI arguments with a local help request before saving. Chain History names the provider used after a run. Spend remains an estimate, and unknown values are not treated as free.

## Contract
`providers.json` sits beside `models.json`. Each key maps to an object with `billing` (`subscription` or `per-token`), `command` (`cmd:<name>`), `prices` keyed by model with input/output and optional cached-input/cache-write dollars per million tokens, `price_updated` (`YYYY-MM-DD`), and ordered `fallbacks` provider names. Current provider prices drive that provider's spend estimates; a missing or stale matching rate stays unknown. Providers without a catalog entry do not alter existing runs.

## Scenarios
- If a provider has subscription billing and current prices, the board shows the mode and table date.
- If a provider has per-token billing, the board labels it per-token and lets the operator edit prices.
- If a selected provider's executable accepts its configured arguments with a local `--help` request, the stage value is saved after the check.
- If the executable is missing or its local argument/help probe fails, the stage value remains unchanged and the board reports the failure.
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
- The board checks supported Claude and Codex CLI invocations with local `--help` after validating their configured arguments. It does not run the saved prompt command or spend quota during a check.
- A 30-day age threshold marks prices as stale.
- Existing profiles and stage values remain valid; a provider selection stores its command reference in the existing models file.

## Test plan
`chain/tests/test_issue_77_provider_catalog.py`, `chain/tests/test_issue_77_command_probe.py`, `chain/tests/test_issue_77_quota_fallback.py`, `chain/tests/test_issue_77_provider_history.py`, `chain/tests/test_issue_77_provider_prices.py`, `chain/tests/test_issue_77_usage_provider_price.py`, `chain/tests/test_issue_77_all_spend_unknown.py`, and `chain/tests/test_issue_77_spend.py` cover provider validation, safe command checks, quota-only fallback, provider history, provider pricing, and unknown spend totals.

## Docs and changelog fragment
`docs/OPERATOR.md`; `changes/77.added.md`.

## Open questions
None.
