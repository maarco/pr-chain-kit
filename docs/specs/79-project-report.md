# Project cost and outcome report

Issue: #79
Status: Implemented
Owner: pr-chain maintainers

## Problem
Budget decisions need a portable view of agent effort and spend. The board already shows token and spend estimates, while the ledger records some actual run cost and duration.

## Goal and non-goals
Export a ledger-only project report as CSV or Markdown. Preserve unknown measurements explicitly. This slice does not add board controls, live GitHub lookups, project estimates, or issue-size collection.

## What people see
`pr-chain report --export csv` emits one row per agent run. `pr-chain report --export markdown` emits outcome rates and issue summaries. Both include issue, PR, size, model, role, actual and estimated effort, actual and estimated cost, outcome, and rework. Missing values appear as `unknown`.

## Contract
The existing `report` command accepts `--export csv|markdown`; without it, existing text and JSON output remain unchanged. The exporter reads `ledger.jsonl` only and performs no network calls. Issue IDs come from issue-build ledger rows and `i<n>` build keys. Actual cost and seconds use agent ledger values; estimates and size remain unknown until the ledger records them. Rework means a failed review verdict or a fix-stage event. Success means the final recorded PR outcome is `MERGED`.

## Scenarios
- If agent cost is absent, the row is retained and `cost_status` says `unknown`.
- If an integer cost or duration is too large to convert safely for numeric validation, the row is retained and that value is `unknown`.
- If PR size or an estimate is absent, the export labels it `unknown` rather than using zero.
- If a PR or issue key has a failed review or fix stage, its report row marks rework true. Rows without a key are not linked to those events.
- If a PR finishes merged, it counts as a success; other final states count in the denominator.
- If no outcomes exist, Markdown reports the rates as `n/a`.

## Failure modes
- Missing ledger: exports have a header and no data rows (CSV) or empty summary (Markdown).
- Torn JSON lines: the ledger reader skips them as in the existing report.
- Missing issue association: issue is `unknown`; spend is still included by PR.
- Missing actual cost: counts as unknown, never as zero.
- Numeric values too large for safe finite-number validation: labeled unknown rather than aborting the export.
- Malformed duration or cost: is labeled unknown in the export.

## Decisions
The issue owner authorized this export slice. The current ledger lacks issue size and estimate fields, so the report exposes them as unknown rather than making up numbers. Export stays local and offline so invoking it cannot contact GitHub.

## Test plan
`chain/tests/test_project_report.py` covers CSV unknown handling and Markdown success/rework summaries using fake ledger rows.

## Docs and changelog fragment
Document the command in `docs/OPERATOR.md`; add `changes/79.added.md`.

## Open questions
None.
