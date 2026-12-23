# Steward pass

Issue: #507
Status: Implemented
Owner: repository maintainers

## Problem

Open issues and pull requests can lack a consistent type label. Manual cleanup competes with the chain for a free slot and can obscure which items are already being handled.

## Goal and non-goals

Provide a scheduled, bounded pass that reports or adds labels from title prefixes, avoids items already labeled or held by a chain, and leaves a ledger event visible in the board. This issue implements Job 1 (`type_labels`) without a model. Jobs 2 (`unreproduced`) and 3 (`stuck`) remain configured placeholders.

## What people see

- `pr-chain steward` runs one pass. Its default mode is `report`, which records proposed labels in the ledger without changing GitHub items or other local state.
- `pr-chain steward --dry-run` prints proposed labels and does not write GitHub items, work state, or ledger rows.
- `act` mode adds the mapped label and a short explanatory comment. Each item consumes two writes.
- The loop starts a pass only after its interval has elapsed, with a free slot, no waiting chain, and no GitHub rate-limit pause.
- The Issues timeline shows steward ledger events even when the issue has no build.

## Contract

- `[steward].jobs` accepts `type_labels`, `unreproduced`, and `stuck`, each set to `off`, `report`, or `act`; all default to `report`.
- `interval_hours` defaults to `2`; `max_writes_per_pass` defaults to `10`; `max_model_calls_per_pass` and `max_model_calls_per_day` default to `3` and `12`.
- `extra_retries` and `extra_rounds` default to `1` and `2` for the later model-backed jobs.
- `[steward].labels.types` maps title prefixes to repository labels and defaults to `fix=bug`, `feat=enhancement`, and `docs=documentation`. Prefix matching accepts optional scopes and a breaking-change marker, case-insensitively.
- `[steward].labels.hold` defaults to `steward-hold`. Excluded items, items with a type label, the hold label, a blocked label, an author outside the configured chain authors, or a live local or shared claim are skipped.
- The GitHub allowlist covers listing and viewing issues, pull requests, and labels; adding a label; commenting; closing an issue; and creating an issue. Other verbs and broader edit flags are refused.
- Each ledger event uses `stage=steward`, `role=steward`, and `job=type_labels`; issue events use the `i<number>` board key so they appear without an issue build.

## Scenarios

- If an open item's title begins with a configured prefix and the target label exists, then report mode records the proposed label without changing the item.
- If the item already has any configured type label, then the pass leaves it alone even when its title maps to another type.
- If the target label is missing from the repository, then the pass records a skip and performs no write.
- If a hold label or live shared claim is present, then the pass leaves the item alone.
- If an item is excluded, has a live local chain claim, or its author is outside the configured chain authors, then the pass leaves it alone.
- If act mode has fewer than two write slots remaining, then the pass skips the item without adding a label or comment.
- If `--dry-run` is set, then the pass makes no GitHub or ledger writes.
- If a requested GitHub operation is outside the allowlist, then it is refused before the GitHub runner is called.

## Failure modes

- An unreadable shared-claim scan stops the pass; it is never treated as an empty claim set.
- A GitHub rate-limit response returns a limited result and is recorded for scheduling.
- A malformed ledger row is ignored when checking the interval; unreadable ledger storage keeps the pass from being scheduled.
- A comment failure remains visible as an error before any label write. If the comment succeeds but the label edit fails, the partial write is recorded; the next pass sees the comment marker and retries the label without posting another comment.
- A missing target label is a skip, not an attempt to create a repository label.
- Concurrent passes serialize on the work directory lock. Act passes also acquire and release the shared issue or PR claim before refreshing and writing an item, so independent hosts cannot act on it at the same time.

## Decisions

- Issue #507 sets `report` as the safe default because maintainers should see proposed labels before enabling writes.
- Issue #507 limits the first implemented job to title metadata so it uses no model calls.
- Issue #507 restricts the write path to labels and an explanatory comment, with both counted against one pass cap.

## Test plan

- `chain/tests/test_steward_labels.py` covers prefix mapping, already-labeled and held items, missing labels, write caps, report and dry-run modes, the GitHub allowlist, repeat safety, concurrency, and the ledger role.
- `chain/tests/test_steward_shared_state.py` checks dry-run claim-cache isolation and act coordination across separate work directories.
- `chain/tests/test_steward_scheduling.py` covers mode defaults, interval recovery, free-slot gating, waiting chains, and rate-limit pauses.
- `chain/tests/test_steward_board.py` proves issue timeline visibility before a build.
- `tests/steward-board-proof.mjs` stages a ledger event in the browser fixture and saves the screenshot.

## Docs and changelog fragment

- `docs/OPERATOR.md` documents the command and settings.
- `changes/507.added.md` records the user-visible feature.

## Open questions

None.
