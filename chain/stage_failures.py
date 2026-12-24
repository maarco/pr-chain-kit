"""Repository-local circuit breaker for repeated machine-caused workflow failures."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import re
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from atomic import write_json_atomic

WINDOW_SECONDS = 24 * 60 * 60
FAILURE_THRESHOLD = 3
FAILURE_STATUSES = frozenset(("STACK-DOWN", "ERROR", "RECOVERY-RETRY"))
NOTIFICATION_RETRY_SECONDS = 300
PROBE_LEASE_SECONDS = 2 * 60 * 60


def normalize_reason(reason: str, *, max_length: int | None = 400) -> str:
    """Remove item-specific identifiers and timing noise while keeping the failure itself distinct."""
    text = str(reason or "unknown machine failure").casefold()
    text = re.sub(r"\b(pull request|pr|issue)\s*#?\s*\d+\b", r"\1 #item", text)
    text = re.sub(r"\b[0-9a-f]{7,40}\b", "<sha>", text)
    text = re.sub(
        r"\b\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:z|[+-]\d{2}:?\d{2})?\b",
        "<time>",
        text,
    )
    normalized = " ".join(text.split())
    return normalized if max_length is None else normalized[:max_length]


def failure_key(stage: str, reason: str) -> str:
    canonical = f"{str(stage).strip().casefold()}\0{normalize_reason(reason, max_length=None)}"
    return hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()[:16]


def _path(work: Path | str) -> Path:
    return Path(work) / "stage-failures.json"


@contextmanager
def _locked(work: Path | str):
    root = Path(work)
    lock_dir = root / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / "stage-failures.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            path = _path(root)
            if path.exists():
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f"stage failure state is unreadable: {exc}") from exc
                if not isinstance(value, dict) or not isinstance(value.get("breakers"), dict):
                    raise RuntimeError("stage failure state has an invalid shape")
                data = value
            else:
                data = {"schema_version": 1, "breakers": {}}
            yield data
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _save(work: Path | str, data: dict) -> None:
    write_json_atomic(_path(work), data, indent=1, newline=True)


def _item(kind: str, number: int) -> dict:
    selected = str(kind or "pr").casefold()
    if selected not in ("pr", "issue") or type(number) is not int or number < 1:
        raise ValueError("stage failure item must be an issue or PR number")
    return {"kind": selected, "number": number}


def _same_item(left: dict, right: dict) -> bool:
    return left.get("kind") == right.get("kind") and left.get("number") == right.get("number")


def _valid_item(value) -> bool:
    return (
        isinstance(value, dict)
        and value.get("kind") in ("pr", "issue")
        and type(value.get("number")) is int
        and value["number"] >= 1
    )


def _valid_timestamp(value) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _validate_breakers(data: dict) -> None:
    """Reject persisted rows whose values cannot support safe gate or resume decisions."""
    for key, row in data["breakers"].items():
        if (
            not isinstance(row, dict)
            or not isinstance(key, str)
            or row.get("key") != key
            or not isinstance(row.get("stage"), str)
            or type(row.get("broken")) is not bool
        ):
            raise RuntimeError("stage failure state has an invalid shape")

        for field in (
            "last_failure_at",
            "broken_at",
            "cleared_at",
            "next_retry_at",
            "probe_started_at",
            "notification_sent_at",
        ):
            value = row.get(field)
            if value is not None and not _valid_timestamp(value):
                raise RuntimeError("stage failure state has an invalid shape")

        affected = row.get("affected_items", [])
        if not isinstance(affected, list) or any(not _valid_item(item) for item in affected):
            raise RuntimeError("stage failure state has an invalid shape")
        probe = row.get("probe_item")
        if probe is not None and not _valid_item(probe):
            raise RuntimeError("stage failure state has an invalid shape")
        if row.get("broken") is True and (
            row.get("cleared_at") is not None
            or not isinstance(row.get("affected_items"), list)
            or not _valid_item(probe)
            or not _valid_timestamp(row.get("next_retry_at"))
        ):
            raise RuntimeError("stage failure state has an invalid shape")

        run_id = row.get("probe_run_id")
        if run_id is not None and not isinstance(run_id, str):
            raise RuntimeError("stage failure state has an invalid shape")
        if (run_id is None) != (row.get("probe_started_at") is None):
            raise RuntimeError("stage failure state has an invalid shape")
        events = row.get("events", [])
        if not isinstance(events, list) or any(
            not isinstance(event, dict)
            or not _valid_item(event)
            or not _valid_timestamp(event.get("at"))
            or not isinstance(event.get("status"), str)
            or event.get("status") not in FAILURE_STATUSES
            for event in events
        ):
            raise RuntimeError("stage failure state has an invalid shape")
        attempt = row.get("notification_attempt")
        if attempt is not None and (
            not isinstance(attempt, dict)
            or not _valid_timestamp(attempt.get("at"))
            or not isinstance(attempt.get("id"), str)
        ):
            raise RuntimeError("stage failure state has an invalid shape")


def _active_for_stage(data: dict, stage: str) -> list[dict]:
    return [
        row
        for row in data["breakers"].values()
        if isinstance(row, dict)
        and row.get("broken") is True
        and row.get("stage") == stage
    ]


def record_failure(
    work: Path | str,
    stage: str,
    reason: str,
    kind: str,
    number: int,
    status: str,
    *,
    run_id: str | None = None,
    now: float | None = None,
    retry_delay_seconds: int = 60 * 60,
) -> dict:
    """Record one completed machine failure and trip after three distinct items within a day."""
    stage = str(stage or "unknown").strip()[:100] or "unknown"
    if not isinstance(status, str) or status not in FAILURE_STATUSES:
        raise ValueError("stage failure status must be a machine-caused end state")
    key = failure_key(stage, reason)
    normalized = normalize_reason(reason)
    item = _item(kind, number)
    stamp = time.time() if now is None else float(now)
    delay = max(0, int(retry_delay_seconds))
    result = {}
    with _locked(work) as data:
        _validate_breakers(data)
        breakers = data["breakers"]
        active = _active_for_stage(data, stage)
        if active:
            row = active[0]
            was_probe = run_id is not None and row.get("probe_run_id") == str(run_id)
            affected = list(row.get("affected_items") or [])
            if not any(_same_item(existing, item) for existing in affected if isinstance(existing, dict)):
                affected.append(item)
            row["affected_items"] = affected
            row["last_failure"] = str(reason or "unknown machine failure")[:400]
            row["last_failure_at"] = stamp
            if run_id is None or was_probe:
                row["probe_run_id"] = None
                row["probe_started_at"] = None
                row["next_retry_at"] = stamp + delay
            _save(work, data)
            result = {**row, "key": row.get("key") or key, "newly_broken": False, "was_probe": was_probe}
        else:
            row = breakers.get(key)
            if not isinstance(row, dict) or row.get("cleared_at") is not None:
                row = {
                    "key": key,
                    "stage": stage,
                    "reason": normalized,
                    "reason_display": str(reason or "unknown machine failure")[:400],
                    "events": [],
                    "broken": False,
                }
                breakers[key] = row
            events = [
                event
                for event in row.get("events", [])
                if isinstance(event, dict)
                and isinstance(event.get("at"), (int, float))
                and 0 <= stamp - event["at"] <= WINDOW_SECONDS
            ]
            events = [event for event in events if not _same_item(event, item)]
            events.append({**item, "at": stamp, "status": str(status)[:40]})
            events.sort(key=lambda event: event["at"])
            row["events"] = events
            items = []
            for event in events:
                candidate = {"kind": event.get("kind"), "number": event.get("number")}
                if not any(_same_item(existing, candidate) for existing in items):
                    items.append(candidate)
            newly_broken = len(items) >= FAILURE_THRESHOLD
            if newly_broken:
                row.update(
                    broken=True,
                    affected_items=items,
                    probe_item=item,
                    probe_run_id=None,
                    probe_started_at=None,
                    next_retry_at=stamp + delay,
                    broken_at=stamp,
                    notification_sent_at=None,
                    notification_attempt=None,
                )
            _save(work, data)
            result = {**row, "key": key, "newly_broken": newly_broken, "was_probe": False}
    return result


def clear_stage(work: Path | str, stage: str, *, now: float | None = None) -> list[str]:
    """Clear every matching failure history when a stage completes successfully."""
    stamp = time.time() if now is None else float(now)
    cleared = []
    changed = False
    with _locked(work) as data:
        _validate_breakers(data)
        for key, row in list(data["breakers"].items()):
            if not isinstance(row, dict) or row.get("stage") != stage:
                continue
            if row.get("broken") is True:
                row["broken"] = False
                row["cleared_at"] = stamp
                row["probe_run_id"] = None
                row["probe_started_at"] = None
                row["events"] = []
                cleared.append(str(key))
            else:
                del data["breakers"][key]
                changed = True
        if cleared or changed:
            _save(work, data)
    return cleared


def gate(
    work: Path | str,
    stage: str,
    kind: str,
    number: int,
    run_id: str,
    *,
    now: float | None = None,
) -> dict | None:
    """Return the active breaker when this item must wait; claim the delayed probe atomically."""
    item = _item(kind, number)
    stamp = time.time() if now is None else float(now)
    if not _path(work).exists():
        return None
    with _locked(work) as data:
        _validate_breakers(data)
        active = _active_for_stage(data, stage)
        if not active:
            return None
        row = active[0]
        probe = row.get("probe_item")
        if not isinstance(probe, dict) or not _same_item(probe, item) or stamp < float(row.get("next_retry_at") or 0):
            return {**row, "gate_allowed": False}
        current_run = row.get("probe_run_id")
        started = row.get("probe_started_at")
        if (
            current_run is not None
            and (
                not isinstance(started, (int, float))
                or stamp - started >= PROBE_LEASE_SECONDS
            )
        ):
            current_run = None
            row["probe_run_id"] = None
            row["probe_started_at"] = None
        if current_run not in (None, str(run_id)):
            return {**row, "gate_allowed": False}
        if current_run is None:
            row["probe_run_id"] = str(run_id)
            row["probe_started_at"] = stamp
            _save(work, data)
        return {**row, "gate_allowed": True}


def release_probe(work: Path | str, key: str, run_id: str) -> bool:
    """Release an unstarted probe lease when a workflow limit prevents its handler from running."""
    if not isinstance(key, str) or not key or not isinstance(run_id, str) or not run_id:
        return False
    if not _path(work).exists():
        return False
    with _locked(work) as data:
        _validate_breakers(data)
        row = data["breakers"].get(key)
        if (
            not isinstance(row, dict)
            or row.get("broken") is not True
            or row.get("probe_run_id") != run_id
        ):
            return False
        row["probe_run_id"] = None
        row["probe_started_at"] = None
        _save(work, data)
        return True


def resume_decision(
    work: Path | str,
    kind: str,
    number: int,
    state: dict | None = None,
    *,
    now: float | None = None,
) -> dict:
    """Decide whether a parked item can resume and whether success cleared its stage breaker."""
    item = _item(kind, number)
    saved = state if isinstance(state, dict) else {}
    stamp = time.time() if now is None else float(now)
    key = saved.get("stage_failure_key") or saved.get("stage_break_key")
    waiting_status = saved.get("status") in ("STACK-DOWN", "ERROR", "RECOVERY-RETRY", "STAGE-BROKEN")
    if not _path(work).exists():
        return {"allowed": True, "cleared": False, "probe": False}
    with _locked(work) as data:
        _validate_breakers(data)
        breakers = data["breakers"]
        referenced = breakers.get(key) if isinstance(key, str) else None
        if waiting_status and isinstance(referenced, dict) and referenced.get("cleared_at") is not None:
            return {"allowed": True, "cleared": True, "probe": False}
        for row in breakers.values():
            if not isinstance(row, dict):
                continue
            affected_items = row.get("affected_items", [])
            if not isinstance(affected_items, list):
                raise TypeError("stage failure state has an invalid shape")
            belongs = (
                row.get("key") == key
                or row.get("stage") == saved.get("stage_failure_stage")
                or any(_same_item(existing, item) for existing in affected_items if isinstance(existing, dict))
            )
            if not belongs:
                continue
            if waiting_status and row.get("cleared_at") is not None:
                return {"allowed": True, "cleared": True, "probe": False}
            if row.get("broken") is not True:
                continue
            probe = row.get("probe_item")
            probe_started = row.get("probe_started_at")
            probe_inflight = (
                row.get("probe_run_id") is not None
                and isinstance(probe_started, (int, float))
                and stamp - probe_started < PROBE_LEASE_SECONDS
            )
            ready = (
                isinstance(probe, dict)
                and _same_item(probe, item)
                and stamp >= float(row.get("next_retry_at") or 0)
                and not probe_inflight
            )
            return {"allowed": ready, "cleared": False, "probe": ready}
        return {"allowed": True, "cleared": False, "probe": False}


def manual_retry(work: Path | str, key: str, *, now: float | None = None) -> dict:
    """Make the one configured probe item eligible immediately without clearing the breaker."""
    stamp = time.time() if now is None else float(now)
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{16}", key):
        raise ValueError("stage failure key must be 16 lowercase hexadecimal characters")
    with _locked(work) as data:
        _validate_breakers(data)
        row = data["breakers"].get(key)
        if not isinstance(row, dict) or row.get("broken") is not True:
            raise ValueError("no active broken stage has that key")
        row["next_retry_at"] = stamp
        _save(work, data)
        return dict(row)


def summaries(work: Path | str, *, now: float | None = None) -> list[dict]:
    """Return active breakers for status and board output, pruning old resolved history."""
    stamp = time.time() if now is None else float(now)
    if not _path(work).exists():
        return []
    result = []
    changed = False
    with _locked(work) as data:
        for key, row in list(data["breakers"].items()):
            try:
                _validate_breakers({"breakers": {key: row}})
            except RuntimeError:
                stage = row.get("stage") if isinstance(row, dict) else None
                result.append(
                    {
                        "stage": stage if isinstance(stage, str) and stage else "unknown",
                        "reason_display": "breaker state is unreadable; affected items remain parked",
                        "affected_items": [],
                        "probe_item": {},
                        "next_retry_at": None,
                        "state_invalid": True,
                    }
                )
                continue
            cleared_at = row.get("cleared_at")
            if isinstance(cleared_at, (int, float)) and stamp - cleared_at > WINDOW_SECONDS:
                del data["breakers"][key]
                changed = True
                continue
            if row.get("broken") is True:
                summary = dict(row)
                result.append(summary)
        if changed:
            _save(work, data)
    return sorted(result, key=lambda row: (str(row.get("stage")), str(row.get("key"))))


def notify_once(work: Path | str, key: str, command: list[str], runner, *, now: float | None = None) -> str:
    """Send one alert for a breaker; failed commands remain eligible for a later retry."""
    stamp = time.time() if now is None else float(now)
    token = uuid.uuid4().hex
    with _locked(work) as data:
        _validate_breakers(data)
        row = data["breakers"].get(key)
        if not isinstance(row, dict) or row.get("broken") is not True:
            return "cleared"
        if row.get("notification_sent_at") is not None:
            return "sent"
        attempt = row.get("notification_attempt")
        if isinstance(attempt, dict) and stamp - float(attempt.get("at") or 0) < NOTIFICATION_RETRY_SECONDS:
            return "pending"
        row["notification_attempt"] = {"at": stamp, "id": token}
        _save(work, data)
        stage = str(row.get("stage") or "unknown")
        reason = str(row.get("reason_display") or row.get("reason") or "unknown machine failure")
        affected = row.get("affected_items") or []
        names = ", ".join(f"{item.get('kind', 'pr')} #{item.get('number')}" for item in affected if isinstance(item, dict))
        message = f"pr-chain stage broken: {stage}; shared reason: {reason}; affected items: {names}"
    try:
        response = runner(*command, message)
        succeeded = getattr(response, "returncode", 1) == 0
    except (OSError, RuntimeError, subprocess.SubprocessError):
        succeeded = False
    with _locked(work) as data:
        row = data["breakers"].get(key)
        if isinstance(row, dict) and isinstance(row.get("notification_attempt"), dict) and row["notification_attempt"].get("id") == token:
            row["notification_attempt"] = None
            if succeeded:
                row["notification_sent_at"] = stamp
            _save(work, data)
    return "sent" if succeeded else "failed"
