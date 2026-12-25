"""Reserve repository-wide build and focus capacity across independent schedulers."""
from dataclasses import replace
from math import inf
from uuid import uuid4

from shared_authority import (
    ClaimConflict,
    ClaimLifecycle,
    LostOwnership,
    PendingEffect,
    ResourceIdentity,
    ResourceKind,
)

REF = "refs/heads/pr-chain-state/capacity"
FILE = "reservations.json"
ACTIVE = {ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING, ClaimLifecycle.TRANSFERRING}


def reserve(
    authority,
    snapshot,
    *,
    max_focus,
    max_open_prs,
    open_pr_count,
    open_pr_numbers=None,
    reconcile_pending=None,
):
    """Atomically place the verified owner in the finite-capacity set.

    ``open_pr_count`` performs an uncached read; ``open_pr_numbers`` does too
    when supplied. Open claim generations remain registered while their old
    heartbeats stop counting against capacity, so a returning owner can be counted again.
    Closed PR claims are released.
    """
    owner = snapshot.record
    is_issue = owner.resource.kind == ResourceKind.ISSUE
    if owner.resource.kind not in (ResourceKind.ISSUE, ResourceKind.PR):
        raise ValueError("only issues and PRs use build capacity")
    max_focus = inf if max_focus == -1 else max_focus
    max_open_prs = inf if max_open_prs == -1 else max_open_prs
    if max_focus == inf and (not is_issue or max_open_prs == inf):
        return True
    return _reserve(
        authority,
        snapshot,
        max_focus=max_focus,
        max_open_prs=max_open_prs,
        open_pr_count=open_pr_count,
        open_pr_numbers=open_pr_numbers,
        reconcile_pending=reconcile_pending,
    )


def _heartbeat_is_stale(authority, record):
    age_ms = authority._utc_ms_clock() - record.heartbeat_at_utc_ms
    window_ms = authority.heartbeat_interval_seconds * authority.missed_heartbeat_count * 1000
    return age_ms > window_ms


def reconcile_closed_claims(authority, *, open_pr_numbers, reconcile_pending=None):
    """Release closed PR claims from the reservation registry, even when no pickup is ready."""
    open_numbers = open_pr_numbers() if callable(open_pr_numbers) else open_pr_numbers
    before = authority.store.read_ref(REF)
    if before is None:
        return 0
    registry = authority.store.read_json(before, FILE)
    repository = registry.get("repository")
    if not isinstance(repository, str) or not isinstance(registry.get("slots"), list):
        raise TypeError("invalid repository capacity registry")
    released = 0
    for entry in registry["slots"]:
        resource = ResourceIdentity.from_dict(entry["resource"])
        if resource.repository != repository:
            raise ValueError("foreign repository capacity reservation")
        if resource.kind != ResourceKind.PR or resource.number in open_numbers:
            continue
        current = authority.read(resource)
        if current is None or current.record.generation != entry["generation"]:
            continue
        if current.record.pending_effect is not None and reconcile_pending is not None:
            if not reconcile_pending(current):
                continue
            current = authority.read(resource)
            if current is None or current.record.generation != entry["generation"]:
                continue
        if current.record.pending_effect is not None:
            continue
        if current.record.lifecycle in (ClaimLifecycle.COMPLETE, ClaimLifecycle.RELEASED):
            continue
        try:
            authority.release_closed_pull_request(current)
        except ClaimConflict:
            continue
        released += 1
    return released


def _reserve(
    authority,
    snapshot,
    *,
    max_focus,
    max_open_prs,
    open_pr_count,
    open_pr_numbers=None,
    reconcile_pending=None,
):
    owner = snapshot.record
    is_issue = owner.resource.kind == ResourceKind.ISSUE
    max_focus = inf if max_focus == -1 else max_focus
    max_open_prs = inf if max_open_prs == -1 else max_open_prs
    if max_focus == inf and (not is_issue or max_open_prs == inf):
        return True
    open_numbers = open_pr_numbers() if callable(open_pr_numbers) else open_pr_numbers
    for _ in range(12):
        before = authority.store.read_ref(REF)
        registry = authority.store.read_json(before, FILE) if before else {"repository": owner.resource.repository, "slots": []}
        if registry.get("repository") != owner.resource.repository or not isinstance(registry.get("slots"), list):
            raise ValueError("invalid repository capacity registry")
        current = authority.read(owner.resource)
        if (current is None or current.record.generation != owner.generation or current.record.run_id != owner.run_id
                or current.record.lifecycle not in ACTIVE):
            raise LostOwnership("ownership changed before reserving capacity")
        open_prs = open_pr_count()
        count = open_prs if type(open_prs) is int else len(open_prs)
        if count < 0:
            raise ValueError("open PR count must be nonnegative")
        retained = []
        held = []
        inherited = False
        registered_owner = False
        for entry in registry["slots"]:
            resource = ResourceIdentity.from_dict(entry["resource"])
            if resource.repository != owner.resource.repository:
                raise ValueError("foreign repository capacity reservation")
            existing = authority.read(resource)
            if existing is None:
                raise ClaimConflict("reserved resource disappeared while checking capacity")
            rec = existing.record
            if rec.generation != entry["generation"]:
                continue
            if resource == owner.resource:
                if rec.generation == owner.generation:
                    inherited = True
                    registered_owner = True
                    retained.append(entry)
                continue
            closed_pr = (
                resource.kind == ResourceKind.PR
                and open_numbers is not None
                and resource.number not in open_numbers
            )
            if closed_pr:
                if rec.pending_effect is not None and reconcile_pending is not None:
                    reconcile_pending(existing)
                    existing = authority.read(resource)
                    if existing is None:
                        raise ClaimConflict("reserved pull request disappeared during effect reconciliation")
                    rec = existing.record
                    if rec.generation != entry["generation"]:
                        ci_wait = (
                            rec.lifecycle == ClaimLifecycle.WAITING
                            and rec.wake_condition == "status:WAITING-CI"
                            and (type(open_prs) is int or resource.number in open_prs)
                        )
                        if rec.lifecycle in ACTIVE or ci_wait or rec.pending_effect is not None:
                            refreshed = {"resource": resource.to_dict(), "generation": rec.generation}
                            retained.append(refreshed)
                            if rec.pending_effect is not None or not _heartbeat_is_stale(authority, rec):
                                held.append(refreshed)
                        continue
                if rec.pending_effect is None:
                    try:
                        authority.release_closed_pull_request(existing)
                    except (LostOwnership, PendingEffect):
                        latest = authority.read(resource)
                        if latest is not None:
                            latest_record = latest.record
                            latest_ci_wait = (
                                latest_record.lifecycle == ClaimLifecycle.WAITING
                                and latest_record.wake_condition == "status:WAITING-CI"
                                and (type(open_prs) is int or resource.number in open_prs)
                            )
                            if (
                                latest_record.lifecycle in ACTIVE
                                or latest_ci_wait
                                or latest_record.pending_effect is not None
                            ):
                                refreshed = {
                                    "resource": resource.to_dict(),
                                    "generation": latest_record.generation,
                                }
                                retained.append(refreshed)
                                if (
                                    latest_record.pending_effect is not None
                                    or not _heartbeat_is_stale(authority, latest_record)
                                ):
                                    held.append(refreshed)
                    continue
            if (resource in current.record.linked_resources and current.record.handoff_operation_id
                    and rec.handoff_operation_id == current.record.handoff_operation_id):
                inherited = True
                retained.append(entry)
                continue
            ci_wait = (rec.lifecycle == ClaimLifecycle.WAITING and rec.wake_condition == "status:WAITING-CI"
                       and (type(open_prs) is int or resource.number in open_prs))
            if rec.lifecycle in ACTIVE or ci_wait or rec.pending_effect:
                retained.append(entry)
                if rec.pending_effect is not None or not _heartbeat_is_stale(authority, rec):
                    held.append(entry)
        # A registered owner can return after one replacement already used its stale slot.
        allowance = 1 if registered_owner else 0
        if (not inherited or registered_owner) and (
            len(held) >= max_focus + allowance
            or (
                is_issue
                and count + sum(s["resource"]["kind"] == "issue" for s in held)
                >= max_open_prs + allowance
            )
        ):
            return False
        if not inherited:
            retained.append({"resource": owner.resource.to_dict(), "generation": owner.generation})
        if retained == registry["slots"]:
            return True
        registry["slots"] = retained
        changed = authority.store.write_json(registry, FILE, parent_oid=before, message="Reserve scheduler capacity")
        revision = authority.store.write_record(replace(current.record, operation_id="reserve:" + uuid4().hex), current.oid)
        if authority.store.compare_and_swap({REF: (before, changed), current.ref: (current.oid, revision)}):
            return True
    raise ClaimConflict("repository capacity changed repeatedly during reservation")


def stale_worker_hold_problem(authority, *, max_focus):
    """Report stale pending effects that hold capacity and whether they fill all focus slots."""
    if max_focus == -1 or max_focus == inf or max_focus < 1:
        return None
    ref = authority.store.read_ref(REF)
    if ref is None:
        return None
    registry = authority.store.read_json(ref, FILE)
    if registry.get("repository") is None or not isinstance(registry.get("slots"), list):
        raise ValueError("invalid repository capacity registry")
    holders = []
    stale_pending = []
    for entry in registry["slots"]:
        resource = ResourceIdentity.from_dict(entry["resource"])
        snapshot = authority.read(resource)
        if snapshot is None or snapshot.record.generation != entry["generation"]:
            continue
        record = snapshot.record
        ci_wait = (
            record.lifecycle == ClaimLifecycle.WAITING
            and record.wake_condition == "status:WAITING-CI"
        )
        if record.lifecycle not in ACTIVE and not ci_wait and record.pending_effect is None:
            continue
        if record.pending_effect is None:
            stale = _heartbeat_is_stale(authority, record)
            if (record.lifecycle in ACTIVE or ci_wait) and not stale:
                holders.append((resource, False, None))
            continue
        stale = _heartbeat_is_stale(authority, record)
        holders.append((resource, stale, record.pending_effect.get("kind", "unknown")))
        if stale:
            stale_pending.append((resource, record.pending_effect.get("kind", "unknown")))
    if not stale_pending:
        return None
    no_live_holders = len(holders) >= max_focus and all(stale for _resource, stale, _effect in holders)
    descriptions = ", ".join(
        f"{resource.kind.value} #{resource.number} ({effect})" for resource, effect in stale_pending
    )
    if no_live_holders:
        what = (
            f"All {len(holders)} focus slots are held by claims with stale heartbeats; "
            f"pending effects remain unresolved: {descriptions}"
        )
        kind = "capacity-held"
    else:
        what = f"Stale claims still hold capacity because pending effects are unresolved: {descriptions}"
        kind = "pending-effect"
    return {
        "kind": kind,
        "what": what,
        "action": "reconcile the pending effects before capacity can be released",
    }
