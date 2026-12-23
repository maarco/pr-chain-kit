# Native issue dependencies and readiness reconciliation

Issue: #671
Status: Implemented
Owner: shared issue intake

## Problem

The shared automatic issue picker uses labels and ownership, but can select an issue with an open GitHub **Blocked by** prerequisite. Projects that coordinate multi-wave work also have to keep readiness labels in sync by hand.

## Goal and non-goals

Treat every open native blocker as a hard prerequisite for issue selection and claim. Let a project opt a marked issue into readiness-label reconciliation after its final blocker closes. Preserve existing issue ownership and all independent holds.

This does not infer approval or merge from issue closure, labels, or PR creation. It does not change PR ownership or create a second claim system.

## What people see

- An open native blocker keeps an issue out of automatic build selection even if the issue is labeled ready or bug.
- A dependency-managed issue can move from `status/blocked-by-dependency` to `status/ready-for-agent` after its final blocker closes.
- A failed dependency read logs a visible reason, skips the issue and retries on a later selection pass.

## Contract

- `chain/github.py:Client.issue_dependency_counts()` reads `Issue.issueDependenciesSummary.blockedBy` for open issues in bounded pages of 100, up to one thousand pages, matching the existing issue-list limit. Counts include native blockers across repositories visible to the controller. A missing page, issue count or API response is an error.
- `chain/shared_steps.py:_eligible_issues()` gates eligible issues on a fresh count map. The shared claim step reads the map again before acquiring an issue. Issue verification reads it again before starting the worker.
- `shared_pick_issue` accepts `dependency_managed_label` (default `status/dependency-managed`) and `dependency_blocked_label` (default `status/blocked-by-dependency`). Applying both labels opts an issue into automatic readiness reconciliation. Keep the dependency-blocked label out of `blocked_labels`; validation rejects that conflict. Other blocked labels remain holds on managed issues.
- Once the issue is open, has no open native blockers, and has no independent hold, assignment or active PR, the verified issue owner removes the dependency-blocked label and adds `status/ready-for-agent` if either change is needed. The write happens while the verified shared issue claim is held.
- Closed native blockers satisfy the dependency gate. A linked PR is not checked for existence or merge state.

## Scenarios

- If an eligible issue has one open blocker and a ready label, then the selector skips it.
- If an issue has two blockers and one remains open, then it stays skipped.
- If all blockers are closed and the issue has the dependency-managed and dependency-blocked labels, then it can be selected and its readiness labels are reconciled after claim verification.
- If the dependency read fails, then the issue is not treated as unblocked and a later selector pass can retry it.
- If a managed issue also has an independent blocked label, human or triage hold, assignment or active PR, then no readiness label is changed and no worker starts.
- If a project does not apply the managed label pair, its label policy remains unchanged; native open blockers still gate selection.

## Failure modes

- GraphQL transport or permission failure: eligible issues are skipped, the reason is logged and selection retries later.
- GitHub schema does not return dependency summaries: fail closed; never interpret the missing field as zero.
- More than one thousand issue pages or a missing cursor: reject the incomplete result rather than return a partial map.
- A blocker opens between selection and acquisition: the claim step rejects the issue before acquisition.
- A blocker or hold appears between acquisition and verification: the current claim is conditionally released before build work starts.
- A label write fails: verification returns an error through the existing shared workflow; the worker does not start.

## Decisions

- Use one paginated GraphQL dependency-count query rather than one request per candidate, keeping a scan to at most one thousand dependency requests and matching the issue-list limit.
- Read counts again at claim and verification because selector state can change between workflow steps.
- Reconcile labels only after the existing issue claim is verified, so writes stay fenced by the current publisher.
- Give the dependency manager a dedicated blocked label; never remove a general `status/blocked` or project hold label.

## Test plan

- `test_automatic_picker_skips_issue_with_open_native_blocker` proves the original regression at automatic selection.
- `test_closed_blockers_pass_but_one_open_blocker_holds` covers closed and mixed dependency states.
- `test_dependency_read_failure_fails_closed_and_logs_retry_reason` covers visible safe failure.
- `test_dependency_managed_label_does_not_override_independent_holds`, `test_dependency_managed_issue_preserves_human_unsupported_and_triage_holds`, `test_dependency_managed_issue_still_respects_assignment_and_claims`, `test_unmanaged_blocked_label_stays_a_hold_after_dependency_closes`, and `test_explicit_managed_issue_ignores_only_its_dependency_hold_label` cover holds and rollout.
- `test_claim_rechecks_native_blockers_before_acquiring_issue` and `test_issue_verify_reconciles_managed_readiness_once` cover the claim boundary and idempotent labels.
- `test_issue_353_github_client.py` covers bounded paging, open versus closed counts and GraphQL failure.

## Docs and changelog fragment

- `docs/OPERATOR.md` documents the selector and project label contract.
- `changes/671.added.md` records the feature.

## Open questions

None.
