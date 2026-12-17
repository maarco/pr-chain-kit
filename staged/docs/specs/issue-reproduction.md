# Issue reproduction verification

Issue: #452  
Status: Implemented  
Owner: issue workflow

## Problem

An issue builder can end with `BLOCKED cannot reproduce`, but the chain trusted that claim. The reproduction commands stayed in the work folder, no second agent checked the issue, and the open bug remained eligible for building.

## Goal and non-goals

Verify an unreproduced build report with an independent agent, make the evidence visible to issue readers, and keep issues that still need reproduction out of the automatic build pool. This does not change issue filters or retries for old failures.

## What people see

The issue handoff comment includes the builder's commands and output plus the verifier's commit, result, test-run counts, commands and output. A verified failure starts another build with the reproduction in its brief. An unconfirmed result adds `status/needs-repro`; the issue stays open unless an operator opts into closing it. The Issues detail shows the verification attempt and result.

## Contract

- `[issue_reproduction].test_runs` is an integer from 1 to 100, default 20.
- `[issue_reproduction].close_if_not_reproduced` is a boolean, default false.
- `issues/<number>/STATE.json` stores the latest `verification` result and bounded report excerpts.
- A `review` stage runs in a read-only worktree pinned to the builder's base commit.
- `status/needs-repro` always blocks automatic issue selection.

## Scenarios

- If a builder ends exactly `BLOCKED cannot reproduce`, then a fresh verifier receives the issue and report before the chain chooses an end state.
- If the issue names a test, then the verifier runs it the configured number of times and records every pass or failure.
- If a test fails or the verifier otherwise reproduces the reported failure, then the chain starts a new build and includes the verification evidence in its brief.
- If verification does not reproduce the issue, then the chain adds `status/needs-repro`, posts both attempts and leaves the issue open by default.
- If `close_if_not_reproduced` is true, then a non-reproduced issue is closed after the label and evidence comment are recorded.
- If verification cannot complete or report the pinned commit, then its result is `INCONCLUSIVE`, the issue is parked for reproduction and its failure details are visible.

## Failure modes

- A verifier cannot start: record `INCONCLUSIVE` and the launch error.
- The verifier writes no report: record `INCONCLUSIVE` and state that no report was produced.
- The verifier reports a different commit: reject its result as `INCONCLUSIVE`.
- A named test runs fewer times than configured: reject its counts as `INCONCLUSIVE`.
- The label write fails: record the error in the handoff comment; local issue state remains blocked.
- A close request fails: record the error and leave the issue open.
- Long output or secret-looking values: scrub local paths and known token formats, then cut each public excerpt to a fixed 3,000 characters.

## Decisions

- Issue #452 requests 20 repetitions by default; the config accepts 1 to 100 runs to keep the stage bounded.
- Keep issues open by default so a transient test pass does not close a valid report.
- Treat missing, mismatched or incomplete verifier evidence as inconclusive instead of accepting it as a reproduction result.

## Test plan

- `chain/tests/test_issue_reproduction.py` exercises the issue build path, non-reproduced handoff, reproduced rebuild, defaults and board projection.
- Existing issue handoff and board display tests cover comments, scrubbing, deduplication and rendering around the new state.

## Docs and changelog fragment

- Update `docs/OPERATOR.md` with verifier behavior and settings.
- Add `changes/452.changed.md`.

## Open questions

None.
