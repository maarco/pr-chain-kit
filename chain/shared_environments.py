"""Repository-scoped discovery of authenticated PR Chain environments."""
from __future__ import annotations

import fcntl
import time
import uuid
from pathlib import Path

from atomic import write_json_atomic

if __package__:
    from .config import tune
    from .shared_config import read_object, validate_environments
else:
    from config import tune
    from shared_config import read_object, validate_environments


def installation_id(work):
    """Keep an opaque local installation identity across controller restarts."""
    file = Path(work) / "environment.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if file.exists():
            return str(uuid.UUID(read_object(file)["id"]))
        value = str(uuid.uuid4())
        write_json_atomic(file, {"id": value}, newline=True)
        return value


def _register(store, repository, environment_id, path, *, now_ms, refresh_seconds, stale_after_seconds, policy_sha256):
    """Merge one publisher-authenticated environment into the remote registry.

    Policy stays in the local manifest section. Only the records observed in the
    last confirmed remote revision are projected back into that section.
    """
    path = Path(path)
    config = read_object(path)
    validate_environments(config)
    policy = config["discovery"]
    if not policy["enabled"]:
        return []
    ref = policy["registry"]["ref"]
    name = policy["registry"]["file"]
    if not environment_id or len(environment_id) > 128:
        raise ValueError("invalid environment ID")
    if refresh_seconds <= 0 or stale_after_seconds < refresh_seconds:
        raise ValueError("invalid environment discovery intervals")
    now_ms = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    for _ in range(12):
        before = store.read_ref(ref)
        registry = store.read_json(before, name) if before is not None else {"schema_version": 1, "records": []}
        if registry.get("schema_version") != 1 or not isinstance(registry.get("records"), list):
            raise ValueError("unsupported environment registry")
        records = registry["records"]
        index = {(r["repository"], r["id"]): r for r in records}
        if len(index) != len(records) or any(r["repository"] != repository for r in records):
            raise ValueError("duplicate or foreign environment registry record")
        identity = (repository, environment_id)
        prev = index.get(identity, {})
        last = prev.get("last_seen_at_utc")
        oid = before
        policy_changed = policy_sha256 is not None and prev.get("policy_sha256") != policy_sha256
        if last is None or policy_changed or now_ms >= last + refresh_seconds * 1000:
            index[identity] = {"id": environment_id, "repository": repository,
                               "registered_at_utc": prev.get("registered_at_utc", now_ms),
                               "last_seen_at_utc": now_ms}
            if digest := policy_sha256 or prev.get("policy_sha256"):
                index[identity]["policy_sha256"] = digest
            registry["records"] = [index[k] for k in sorted(index)]
            oid = store.write_json(registry, name, parent_oid=before, message="Update environment registry")
            if not store.compare_and_swap({ref: (before, oid)}, allowed_refs=(ref,)):
                continue
        # Another process may have published since our own update. Serialize the
        # refresh locally and load the current remote revision inside that lock.
        with Path(str(path) + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = store.read_ref(ref)
            if current is None:
                raise RuntimeError("environment registry disappeared during refresh")
            confirmed = registry if current == oid else store.read_json(current, name)
            config = read_object(path)
            rows = []
            for record in confirmed["records"]:
                last_seen = record["last_seen_at_utc"]
                age_ms = now_ms - last_seen
                status = "unknown" if age_ms < 0 else ("stale" if age_ms >= stale_after_seconds * 1000 else "active")
                rows.append({**record, "status": status})
            if config.get("records") != rows:
                config["records"] = rows
                write_json_atomic(path, config, indent=2, newline=True)
        return rows
    raise RuntimeError("environment registration conflicted repeatedly")


def register(store, repository, environment_id, path, *, now_ms=None, refresh_seconds=None, stale_after_seconds=None,
             policy_sha256=None):
    """Refresh discovery and mark cached visibility unknown if GitHub cannot confirm it."""
    refresh_seconds = tune("environment_refresh_seconds") if refresh_seconds is None else refresh_seconds
    stale_after_seconds = tune("environment_stale_seconds") if stale_after_seconds is None else stale_after_seconds
    from shared_authority import RefStoreError
    try:
        return _register(store, repository, environment_id, path, now_ms=now_ms,
                         refresh_seconds=refresh_seconds, stale_after_seconds=stale_after_seconds, policy_sha256=policy_sha256)
    except RefStoreError:
        path = Path(path)
        with Path(str(path) + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            config = read_object(path)
            records = config.get("records", [])
            if any(r.get("status") != "unknown" for r in records):
                config["records"] = [{**r, "status": "unknown"} for r in records]
                write_json_atomic(path, config, indent=2, newline=True)
        raise
