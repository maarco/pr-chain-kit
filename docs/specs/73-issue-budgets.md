# Per-issue spend budgets

Issue: #73
Status: Implemented
Owner: pr-chain maintainers

## Problem

The chain records agent spend after a run but has no planned amount for an issue. A project cannot compare estimates with actual spend or stop work when an issue exceeds its budget.

## Goal and non-goals

When enabled, estimate an issue before its builder starts, allow a configured size override, stop at a later agent-stage boundary after known spend exceeds either budget, and show issue estimates against actuals. Budgets are opt-in so existing installations keep their current behavior.

This slice does not add a live editor for estimates, organization-level learned calibration, size or tag management UI, or automatic effort-tag discovery from arbitrary prose.

## What people see

The issue state records its estimated size, dollar and token budgets, and estimate basis (acceptance item count, named file count, and effort tags). `[budgets.overrides]` can choose a size for an issue number. At a stage boundary, an exceeded budget or usage that cannot be verified against an active limit parks the PR as `NEEDS-PERSON`. The Spend page estimates all fetched open issues before work starts, then shows actual/budget dollars and tokens; missing actual dollars display as unknown.

## Contract

`[budgets] enabled = false` is the safe default. Shipped sizes are small ($2, 100,000 tokens), medium ($10, 500,000), large ($25, 1,250,000), extra large ($50, 2,500,000), and extra extra large ($100, 5,000,000). These are initial defaults and should be tuned using recorded spend. Built-in effort tags are `ui` (+1 estimate step), `tests:shallow` (-1), `tests:normal` (no adjustment), `tests:deep` (+2), `tests:extra_deep` (+3), and `tests:extra_extra_large` (+4); tag step values are configurable. The selected size is capped at extra extra large. `[budgets.overrides]` maps quoted issue-number keys to a size name. An override changes the selected budget while preserving the original estimate and basis.

## Scenarios

- If budgets are disabled, issue builds and PR stages keep their existing behavior.
- If budgets are enabled, the Spend page shows estimates for fetched open issues; before a builder starts, the chain saves that issue's estimate and basis.
- If a size override exists, the selected size controls both USD and token budgets.
- If either known issue spend total exceeds its budget, the next agent stage does not start and the chain parks for a person.
- If actual usage is missing for any included run, the actual stays unknown and is not treated as zero; if an active limit cannot be checked, the next agent stage parks for a person.

## Failure modes

- Missing issue state: skip budget enforcement until a planned budget exists.
- Missing or unreadable PR links: do not charge an unrelated issue.
- Unknown actual dollar cost: keep the displayed actual unknown; if a dollar budget is active, park at the next stage boundary because the limit cannot be checked.
- Unknown token usage: keep the token total unknown; if a token budget is active, park at the next stage boundary because the limit cannot be checked.
- Unknown size override: reject it during budget resolution instead of silently selecting another size.
- Missing usage log: ledger usage stays unknown; it is not recorded as zero.

## Decisions

- Estimates use counts of acceptance bullets, named paths, and configured effort-tag steps. Maintainers can tune the default amounts from their ledger data.
- Enforcement checks at `run_agent`, the shared boundary before each stage agent in both chain runners.
- Budgets default off to preserve existing behavior for current installations.

## Test plan

`chain/tests/test_issue_budgets.py` covers estimate basis, optional size override, the over-budget boundary result, and unknown cost aggregation. `tests/spend-budget-proof.mjs` stages fake Spend API data and saves a screenshot without model calls.

## Docs and changelog fragment

Update `docs/OPERATOR.md`; add `changes/73.added.md`.

## Open questions

None.
