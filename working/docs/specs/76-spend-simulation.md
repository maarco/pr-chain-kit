# Issue batch spend simulation

Issue: #76  
Status: Implemented  
Owner: pr-chain maintainers

## Problem
Operators cannot estimate the resource cost of a set of issues before building them. The local ledger records completed agent-run tokens, dollar estimates, and elapsed seconds.

## Goal and non-goals
Provide a local, read-only command that estimates tokens, dollars, and time for selected issue numbers from those recorded runs. Saved scenarios, later actual comparisons, and live issue lookup are outside this slice.

## What people see
`pr-chain simulate-spend 123 124` prints low/high ranges for tokens, dollars, and time, the selected assumptions, and per-stage sample support. Unsupported metrics print `unknown`.

## Contract
The command reads `<work>/ledger.jsonl` and accepts exact per-stage model filters for build, review, fix, and gate; `--effort low|medium|high`; `--parallelism 1..100`; and `--review-rounds 1..20`. It treats each issue as one build, the selected review count, one fix per preceding review, and one gate. The effort multipliers are 0.75, 1.0, and 1.5. Parallelism affects elapsed time only. At least three samples are required for each stage metric.

## Scenarios
- If matching stage records have enough metrics, the command prints an aggregate low/high range.
- If any required stage has fewer than three valid samples for a metric, the aggregate metric is `unknown` and the output shows stage support.
- If the work ledger is missing, all estimates are unknown and the command exits successfully.
- If the user supplies an invalid issue, effort, parallelism, or review count, the command exits with a readable validation error.

## Failure modes
- Missing ledger: report unknown estimates without creating or contacting a service.
- Malformed ledger rows: skip them and use valid records.
- Insufficient stage samples: report unknown rather than treating missing data as zero.
- Missing metric values: that metric remains unknown when its sample threshold is not met.
- Invalid selection controls: print a command error before estimating.

## Decisions
Use the local ledger as the only source so simulation performs no cloud calls. Use min/max observed runs for a plain, inspectable range and a three-run threshold to avoid presenting a single run as a supported estimate.

## Test plan
`chain/tests/test_issue_76_spend_simulate.py` invokes the public CLI with a fake ledger and checks estimates, sample support, and unknown model data.

## Docs and changelog fragment
`docs/OPERATOR.md`; `changes/76.added.md`.

## Open questions
Saved scenarios and later actual comparisons remain future work.
