"""Reserve repository-wide build and focus capacity across independent schedulers."""
from dataclasses import replace
from math import inf
from uuid import uuid4

from shared_authority import (
    ClaimConflict,
    ClaimLifecycle,
    LostOwnership,
    ResourceIdentity,
    ResourceKind,
)

REF = "refs/heads/pr-chain-state/capacity"
FILE = "reservations.json"
ACTIVE = {ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING, ClaimLifecycle.TRANSFERRING}


def _holding(record, number, open_prs):
    """Why a claim of the reserved generation still holds its place, or None."""
    if record.lifecycle in ACTIVE:
        return "being worked on"
    if (record.lifecycle == ClaimLifecycle.WAITING and record.wake_condition == "status:WAITING-CI"
            and (type(open_prs) is int or number in open_prs)):
        return "waiting for CI checks"
    return "an unconfirmed GitHub change is open" if record.pending_effect else None


def open_pr_places_taken(authority, repository, *, max_open_prs, open_prs):
    """Read-only: the open-PR places in use when a new issue would be refused one, else None (#898).

    Choosing calls this so a slot does not claim an issue reserve() can only refuse.
    reserve() stays the check that counts when two hosts choose at the same time.
    """
    if max_open_prs in (-1, inf):
        return None
    taken = len(open_prs)
    before = authority.store.read_ref(REF)
    if before:
        for entry in authority.store.read_json(before, FILE)["slots"]:
            resource = ResourceIdentity.from_dict(entry["resource"])
            if resource.repository != repository or resource.kind != ResourceKind.ISSUE:
                continue
            existing = authority.read(resource)
            if existing is None or existing.record.generation != entry["generation"]:
                continue
            rec = existing.record
            if _holding(rec, resource.number, open_prs) and (rec.pending_effect or not _heartbeat_is_stale(authority, rec)):
                taken += 1
    return taken if taken >= max_open_prs else None


def release_held_ci_wait(authority, snapshot):
    """Atomically release one held CI-waiting PR's place without changing its saved state."""
    owner = snapshot.record
    if owner.resource.kind != ResourceKind.PR:
        return False
    for _ in range(12):
        before = authority.store.read_ref(REF)
        if before is None:
            return False
        registry = authority.store.read_json(before, FILE)
        if registry.get("repository") != owner.resource.repository or not isinstance(registry.get("slots"), list):
            raise ValueError("invalid repository capacity registry")
        current = authority.read(owner.resource)
        if current is None or current.record.generation != owner.generation:
            return False
        record = current.record
        if (record.lifecycle != ClaimLifecycle.WAITING or record.wake_condition != "status:WAITING-CI"
                or record.pending_effect is not None):
            return False
        slots = []
        found = False
        for entry in registry["slots"]:
            resource = ResourceIdentity.from_dict(entry["resource"])
            if resource.repository != owner.resource.repository:
                raise ValueError("foreign repository capacity reservation")
            if resource == owner.resource and entry["generation"] == owner.generation:
                found = True
                continue
            slots.append(entry)
        if not found:
            return False
        registry["slots"] = slots
        changed = authority.store.write_json(registry, FILE, parent_oid=before,
                                             message="Release held CI-waiting PR capacity")
        revision = authority.store.write_record(replace(record, operation_id="release-held:" + uuid4().hex),
                                                current.oid)
        if authority.store.compare_and_swap({REF: (before, changed), current.ref: (current.oid, revision)}):
            return True
    raise ClaimConflict("repository capacity changed repeatedly while releasing a held CI-waiting PR")


def reserve(
    authority,
    snapshot,
    *,
    max_focus,
    max_open_prs,
    open_pr_count,
    open_pr_numbers=None,
    reconcile_pending=None,
    held=None,
    report=None,
):
    """Atomically place the verified owner in the finite-capacity set.

    ``open_pr_count`` performs an uncached read; a callable ``open_pr_numbers``
    is re-read before any closed-claim release. Open claim generations remain
    registered while their old heartbeats stop counting against capacity, so a
    returning owner can be counted again.
    Closed PR claims are released.
    held(number) says a PR is on the hold list: while it only waits for CI no run may take it, so it takes no place (#923).
    A `report` dict receives what was counted, for the place log (#728).
    """
    owner = snapshot.record
    is_issue = owner.resource.kind == ResourceKind.ISSUE
    if owner.resource.kind not in (ResourceKind.ISSUE, ResourceKind.PR):
        raise ValueError("only issues and PRs use build capacity")
    max_focus = inf if max_focus == -1 else max_focus
    max_open_prs = inf if max_open_prs == -1 else max_open_prs
    if max_focus == inf and (not is_issue or max_open_prs == inf):
        if report is not None:
            report.update(limit=max_focus)
        return True
    if callable(open_pr_numbers):
        authority._open_pr_numbers_provider = open_pr_numbers
    return _reserve(
        authority,
        snapshot,
        max_focus=max_focus,
        max_open_prs=max_open_prs,
        open_pr_count=open_pr_count,
        open_pr_numbers=open_pr_numbers,
        reconcile_pending=reconcile_pending,
        on_hold_list=held,
        report=report,
    )


def _heartbeat_is_stale(authority, record):
    age_ms = authority._utc_ms_clock() - record.heartbeat_at_utc_ms
    window_ms = authority.heartbeat_interval_seconds * authority.missed_heartbeat_count * 1000
    return age_ms > window_ms


def reconcile_closed_claims(authority, *, open_pr_numbers, reconcile_pending=None):
    """Release closed PR claims only after a live open-number read, even without a pickup."""
    open_pr_numbers_reader = (
        open_pr_numbers
        if callable(open_pr_numbers)
        else getattr(authority, "_open_pr_numbers_provider", None)
    )
    authority._open_pr_numbers_provider = None
    open_numbers = open_pr_numbers_reader() if callable(open_pr_numbers_reader) else open_pr_numbers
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
        if not callable(open_pr_numbers_reader):
            continue
        try:
            authority.release_closed_pull_request(
                replace(current, open_pr_numbers=open_pr_numbers_reader)
            )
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
    on_hold_list=None,
    report=None,
):
    owner = snapshot.record
    is_issue = owner.resource.kind == ResourceKind.ISSUE
    max_focus = inf if max_focus == -1 else max_focus
    max_open_prs = inf if max_open_prs == -1 else max_open_prs
    if max_focus == inf and (not is_issue or max_open_prs == inf):
        return True
    open_numbers = open_pr_numbers() if callable(open_pr_numbers) else open_pr_numbers
    released = []  # over all tries: a claim is released once, also when the registry write has to be repeated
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
        why_held = {}
        on_hold = []
        inherited = False
        registered_owner = False
        owner_key = (owner.resource.ref, owner.generation)
        returning = []
        live = {}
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
                    stale = _heartbeat_is_stale(authority, rec)
                    owner_is_held = rec.pending_effect is not None or rec.lifecycle in ACTIVE and not stale
                    key = (resource.ref, rec.generation)
                    if owner_is_held:
                        live[key] = resource
                        if entry.get("stale") is True and rec.pending_effect is None:
                            returning.append(key)
                    retained_entry = dict(entry)
                    if rec.pending_effect is None and stale:
                        retained_entry["stale"] = True
                    retained.append(retained_entry)
                continue
            closed_pr = (
                resource.kind == ResourceKind.PR
                and callable(open_pr_numbers)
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
                                why_held[resource.ref] = _holding(rec, resource.number, open_prs)
                        continue
                if rec.pending_effect is None:
                    try:
                        authority.release_closed_pull_request(
                            replace(existing, open_pr_numbers=open_pr_numbers)
                        )
                        if rec.lifecycle not in (ClaimLifecycle.COMPLETE, ClaimLifecycle.RELEASED):
                            released.append((resource.kind.value, resource.number))
                    except ClaimConflict:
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
                                    why_held[resource.ref] = _holding(latest_record, resource.number, open_prs)
                    continue
            if (resource in current.record.linked_resources and current.record.handoff_operation_id
                    and rec.handoff_operation_id == current.record.handoff_operation_id):
                inherited = True
                retained.append(entry)
                continue
            ci_wait = (rec.lifecycle == ClaimLifecycle.WAITING and rec.wake_condition == "status:WAITING-CI"
                       and (type(open_prs) is int or resource.number in open_prs))
            if (ci_wait and on_hold_list is not None and resource.kind == ResourceKind.PR and not rec.pending_effect
                    and on_hold_list(resource.number)):
                on_hold.append((resource.kind.value, resource.number))
                continue
            active = rec.lifecycle in ACTIVE or ci_wait
            stale = rec.pending_effect is None and _heartbeat_is_stale(authority, rec)
            if active or rec.pending_effect is not None:
                retained_entry = dict(entry)
                if stale:
                    retained_entry["stale"] = True
                elif entry.get("stale") is True and rec.pending_effect is None:
                    returning.append((resource.ref, rec.generation))
                retained.append(retained_entry)
                if rec.pending_effect is not None or not stale:
                    key = (resource.ref, rec.generation)
                    live[key] = resource
                    held.append(retained_entry)
                    why_held[resource.ref] = _holding(rec, resource.number, open_prs)
            elif (resource.kind == ResourceKind.PR and rec.lifecycle == ClaimLifecycle.WAITING
                  and rec.wake_condition == "status:WAITING-CI"
                  and (resource.kind.value, resource.number) not in released):
                released.append((resource.kind.value, resource.number))
        returning_keys = set(returning)
        held = [
            entry
            for entry in held
            if (ResourceIdentity.from_dict(entry["resource"]).ref, entry["generation"]) not in returning_keys
        ]
        base_live = {key: resource for key, resource in live.items() if key not in returning_keys}
        base_focus = len(base_live)
        base_open = count + sum(resource.kind == ResourceKind.ISSUE for resource in base_live.values())

        overflow = registry.get("overflow_owner")
        overflow_key = None
        if overflow is not None:
            if not isinstance(overflow, dict) or "resource" not in overflow or "generation" not in overflow:
                raise ValueError("invalid repository capacity overflow owner")
            overflow_resource = ResourceIdentity.from_dict(overflow["resource"])
            overflow_key = (overflow_resource.ref, overflow["generation"])
        overflow_active = overflow_key in base_live and (
            base_focus > max_focus or base_open > max_open_prs
        )
        held_issues = sum(
            ResourceIdentity.from_dict(entry["resource"]).kind == ResourceKind.ISSUE for entry in held
        )
        needs_allowance = len(held) >= max_focus or (is_issue and count + held_issues >= max_open_prs)
        allowance = 0
        if overflow_active:
            if owner_key == overflow_key:
                allowance = 1
        elif registered_owner and needs_allowance:
            first_returner = returning[0] if returning else None
            if owner_key not in returning_keys or owner_key == first_returner:
                allowance = 1
        holders = [(resource.kind.value, resource.number, why_held[resource.ref])
                   for resource in (ResourceIdentity.from_dict(entry["resource"]) for entry in held)]
        if report is not None:
            report.update(limit=max_focus, holders=holders, released=released, on_hold=on_hold, open_prs=count,
                          full=None if len(held) < max_focus else "all places are taken")
        if (not inherited or registered_owner) and (
            len(held) >= max_focus + allowance
            or (
                is_issue
                and count + held_issues >= max_open_prs + allowance
            )
        ):
            if report is not None:
                report["full"] = report["full"] or f"the limit of {max_open_prs} open chain pull requests is reached"
            return False
        if owner_key in returning_keys:
            for entry in retained:
                if (ResourceIdentity.from_dict(entry["resource"]).ref, entry["generation"]) == owner_key:
                    entry.pop("stale", None)
                    break
        if not inherited:
            retained.append({"resource": owner.resource.to_dict(), "generation": owner.generation})
        next_overflow = overflow if overflow_active else None
        if allowance and needs_allowance and registered_owner and not overflow_active:
            next_overflow = {"resource": owner.resource.to_dict(), "generation": owner.generation}
        if retained == registry["slots"] and next_overflow == overflow:
            if report is not None:
                report.update(
                    full=None,
                    holders=[*holders, (owner.resource.kind.value, owner.resource.number, "being worked on")],
                )
            return True
        registry["slots"] = retained
        if next_overflow is None:
            registry.pop("overflow_owner", None)
        else:
            registry["overflow_owner"] = next_overflow
        changed = authority.store.write_json(registry, FILE, parent_oid=before, message="Reserve scheduler capacity")
        revision = authority.store.write_record(replace(current.record, operation_id="reserve:" + uuid4().hex), current.oid)
        if authority.store.compare_and_swap({REF: (before, changed), current.ref: (current.oid, revision)}):
            if report is not None:
                report.update(
                    full=None,
                    holders=[*holders, (owner.resource.kind.value, owner.resource.number, "being worked on")],
                )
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
            f"All {max_focus} focus slots are held by claims with stale heartbeats; "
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
