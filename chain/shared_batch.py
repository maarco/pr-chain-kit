"""Fence each batch publication with the current generation of every member PR."""
import hashlib
import json
import re
import uuid
from contextlib import contextmanager
from dataclasses import replace

from shared_authority import (
    ClaimConflict,
    ClaimLifecycle,
    EffectStatus,
    LostOwnership,
    ResourceKind,
)
from shared_publisher import PendingEffect, Publisher


class _BatchAuthority:
    def __init__(self, authority, snapshots, *, branch_prefix="merge-flow/batch"):
        members = sorted(snapshots, key=lambda member: member.record.resource.number)
        resources = [member.record.resource for member in members]
        if not resources or any(r.kind != ResourceKind.PR for r in resources):
            raise ValueError("batch publication requires PR claims")
        if len(set(resources)) != len(resources) or len({r.repository for r in resources}) != 1:
            raise ValueError("each batch member must be a distinct PR in the same repository")
        self.members = members
        self.claims = authority
        self.store = authority.store
        self.branch_prefix = branch_prefix

    @contextmanager
    def serialize_operation(self, _snapshot=None):
        with self.claims.serialize_resources(
            member.record.resource for member in self.members
        ):
            yield

    def _read_members(self):
        latest = []
        for member in self.members:
            before = member.record
            current = self.claims.read(before.resource)
            if (current is None or current.record.generation != before.generation
                    or current.record.run_id != before.run_id
                    or current.record.lifecycle not in (ClaimLifecycle.WORKING, ClaimLifecycle.CLAIMED)):
                raise LostOwnership(f"batch member PR {before.resource.number} has lost ownership")
            latest.append(current)
        return latest

    def _update(self, members, changed, update_ref=None):
        changes = {member.ref: (member.oid, self.store.write_record(record, member.oid))
                   for member, record in zip(members, changed, strict=True)}
        if update_ref:
            changes.update(update_ref)
        return self.store.compare_and_swap(changes, allowed_refs=tuple(update_ref or ()))

    def _intent(self, op, kind, details):
        return {"operation_id": op, "kind": kind, "details": details,
                "batch": [[m.record.resource.number, m.record.generation] for m in self.members]}

    def begin_effect(self, snapshot, operation_id, kind, details):
        with self.serialize_operation(snapshot):
            return self._begin_effect_locked(snapshot, operation_id, kind, details)

    def _begin_effect_locked(self, snapshot, operation_id, kind, details):
        intent = self._intent(operation_id, kind, details)
        legacy_details = ({key: value for key, value in details.items() if key != "body"}
                          if isinstance(details.get("body"), str) else None)
        for _ in range(8):
            members = self._read_members()
            if all(operation_id in m.record.effect_results for m in members):
                return EffectStatus(operation_id, pending=False, completed=True, started=False,
                                    result=members[0].record.effect_results[operation_id])
            pending = [m.record.pending_effect for m in members]
            if all(p == intent for p in pending):
                return EffectStatus(operation_id, pending=True, completed=False, started=False)
            if kind == "github-timeline" and all(
                isinstance(p, dict)
                and all(p.get(key) == value for key, value in intent.items() if key != "details")
                and (p.get("details") == details
                     or (legacy_details is not None and p.get("details") == legacy_details))
                for p in pending
            ):
                return EffectStatus(operation_id, pending=True, completed=False, started=False)
            if any(p is not None for p in pending) or any(operation_id in m.record.effect_results for m in members):
                raise PendingEffect("a batch member has another pending or partially recorded operation")
            pending_effect = intent
            if kind == "github-timeline":
                pending_effect = {**intent, "started_at_utc_ms": self.claims._utc_ms_clock()}
            records = [replace(m.record, operation_id=operation_id, pending_effect=pending_effect)
                       for m in members]
            if self._update(members, records):
                return EffectStatus(operation_id, pending=True, completed=False, started=True)
        raise ClaimConflict("batch members changed repeatedly before publishing")

    def retry_pending_timeline_effect(self, _snapshot, operation_id, max_age_ms):
        if type(max_age_ms) is not int or max_age_ms < 1:
            raise ValueError("timeline effect age limit must be a positive integer")
        with self.serialize_operation():
            for _ in range(8):
                members = self._read_members()
                expected = [[m.record.resource.number, m.record.generation] for m in members]
                pending = [m.record.pending_effect for m in members]
                if any(
                    not isinstance(effect, dict)
                    or effect.get("operation_id") != operation_id
                    or effect.get("kind") != "github-timeline"
                    or effect.get("batch") != expected
                    for effect in pending
                ):
                    return False
                without_start = [
                    {key: value for key, value in effect.items() if key != "started_at_utc_ms"}
                    for effect in pending
                ]
                if any(effect != without_start[0] for effect in without_start[1:]):
                    return False
                started_at = [self.claims._pending_effect_started_at(member, effect)
                              for member, effect in zip(members, pending, strict=True)]
                now = self.claims._utc_ms_clock()
                if any(value is None for value in started_at):
                    return False
                # Legacy batch effects derive age from each member's claim commit.
                latest_started_at = max(value for value in started_at if value is not None)
                if now < latest_started_at or now - latest_started_at < max_age_ms:
                    return False
                retried = {**pending[0], "started_at_utc_ms": now, "retry_id": str(uuid.uuid4())}
                records = [replace(member.record, pending_effect=retried) for member in members]
                if self._update(members, records):
                    return True
            raise ClaimConflict("batch members changed repeatedly while retrying a timeline effect")

    def finish_effect(self, snapshot, operation_id, result):
        with self.serialize_operation(snapshot):
            return self._finish_effect_locked(snapshot, operation_id, result)

    def _finish_effect_locked(self, snapshot, operation_id, result):
        for _ in range(8):
            members = self._read_members()
            if all(operation_id in m.record.effect_results for m in members):
                return
            expected = [[m.record.resource.number, m.record.generation] for m in members]
            if any(not m.record.pending_effect or m.record.pending_effect.get("operation_id") != operation_id
                   or m.record.pending_effect.get("batch") != expected for m in members):
                raise PendingEffect("batch operation no longer matches all member claims")
            records = [replace(m.record, pending_effect=None, operation_id=operation_id + ":complete",
                               effect_results={**m.record.effect_results, operation_id: result}) for m in members]
            if self._update(members, records):
                return
        raise ClaimConflict("batch members changed repeatedly while recording completion")

    def drop_effect(self, snapshot, operation_id, *, require_workers_gone=False):
        """Forget a write only while every member still holds this batch operation."""
        with self.serialize_operation(snapshot):
            members = self._read_members()
            if require_workers_gone:
                from shared_visibility import worker_gone

                if not all(worker_gone(member.record) for member in members):
                    return False
            expected = [[m.record.resource.number, m.record.generation] for m in members]
            if any(not m.record.pending_effect
                   or m.record.pending_effect.get("operation_id") != operation_id
                   or m.record.pending_effect.get("batch") != expected for m in members):
                return False
            return self._update(members, [replace(m.record, pending_effect=None, operation_id=operation_id + ":dropped")
                                          for m in members])

    def update_branch(self, ref, expected_oid, new_oid, *, operation_id):
        with self.serialize_operation():
            return self._update_branch_locked(ref, expected_oid, new_oid, operation_id=operation_id)

    def _update_branch_locked(self, ref, expected_oid, new_oid, *, operation_id):
        if not re.fullmatch(r"refs/heads/" + re.escape(self.branch_prefix) + r"-[0-9]{8}-[0-9]{6}", ref):
            raise ValueError("branch is outside the configured batch namespace")
        fingerprint = hashlib.sha256(json.dumps([ref, expected_oid, new_oid]).encode()).hexdigest()
        for _ in range(8):
            members = self._read_members()
            if any(m.record.pending_effect is not None for m in members):
                raise PendingEffect("a batch member has an unresolved GitHub operation")
            if all(m.record.effect_results.get(operation_id) == fingerprint for m in members):
                return self.store.read_ref(ref) == new_oid
            if any(operation_id in m.record.effect_results for m in members):
                raise ClaimConflict("batch operation ID already used")
            if self.store.read_ref(ref) != expected_oid:
                return False
            records = [replace(m.record, operation_id=operation_id, effect_results={
                **m.record.effect_results, operation_id: fingerprint}) for m in members]
            if self._update(members, records, {ref: (expected_oid, new_oid)}):
                return True
        raise ClaimConflict("batch members changed repeatedly while publishing the branch")


class BatchPublisher(Publisher):
    def __init__(self, authority, snapshots, *, branch_prefix="merge-flow/batch"):
        super().__init__(_BatchAuthority(authority, snapshots, branch_prefix=branch_prefix), None)

    def update_branch(self, ref, expected_oid, new_oid, *, operation_id):
        return self.authority.update_branch(ref, expected_oid, new_oid, operation_id=operation_id)

    def delete_branch(self, ref, expected_oid, *, operation_id):
        if not expected_oid:
            raise ValueError("batch deletion requires the exact existing branch revision")
        return self.update_branch(ref, expected_oid, None, operation_id=operation_id)
