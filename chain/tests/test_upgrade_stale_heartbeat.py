"""Stale and reused-PID loop heartbeats must be pruned so they cannot hold an upgrade drain indefinitely."""
import json
import os
import pathlib
import sys
import tempfile
import time


def _load_updates():
    root = pathlib.Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from pr_chain_kit import updates
    return updates


def _make_stub_managed(tmp: pathlib.Path) -> pathlib.Path:
    managed = tmp / "managed"
    (managed / "releases" / "v0.1.0").mkdir(parents=True)
    (managed / "bin").mkdir()
    (managed / "bin" / "pr-chain").write_text("#!/bin/sh\n", encoding="utf-8")
    (managed / "current").symlink_to(pathlib.Path("releases/v0.1.0"))
    (managed / "state" / "loops").mkdir(parents=True)
    return managed


def main():
    updates = _load_updates()
    with tempfile.TemporaryDirectory(prefix="pr-chain-stale-hb-") as raw_tmp:
        managed = _make_stub_managed(pathlib.Path(raw_tmp))
        pid = os.getpid()
        hb_path = managed / "state" / "loops" / f"{pid}.json"

        # 1. A live unrelated PID with an expired heartbeat must be pruned and must not block drain.
        hb_path.write_text(json.dumps({
            "pid": pid,
            "slug": "org/stale",
            "release": "v0.1.0",
            "active_chains": 7,
            "draining": False,
            "updated_at": int(time.time()) - 3600,
        }), encoding="utf-8")
        assert updates.active_loops(managed) == [], "stale heartbeat for a live reused PID must be pruned"
        assert updates.total_active_chains(managed) == 0
        assert not hb_path.exists(), "pruned stale heartbeat file must be removed"

        # 2. A missing or non-numeric updated_at must be pruned even when PID is alive.
        hb_path.write_text(json.dumps({
            "pid": pid,
            "slug": "org/corrupt",
            "release": "v0.1.0",
            "active_chains": 3,
        }), encoding="utf-8")
        assert updates.active_loops(managed) == [], "heartbeat without numeric updated_at must be pruned"
        assert not hb_path.exists()

        # 3. An unsupported oversized timestamp must be pruned without aborting status.
        hb_path.write_text(json.dumps({
            "pid": pid,
            "slug": "org/oversized-timestamp",
            "release": "v0.1.0",
            "active_chains": 3,
            "updated_at": 10**1000,
        }), encoding="utf-8")
        assert updates.active_loops(managed) == [], "oversized heartbeat timestamp must be pruned"
        assert not hb_path.exists()

        # 4. Immediate PID reuse (fresh timestamp, mismatched process start time) must be pruned.
        hb_path.write_text(json.dumps({
            "pid": pid,
            "slug": "org/reused",
            "release": "v0.1.0",
            "active_chains": 4,
            "draining": False,
            "updated_at": int(time.time()),
            "process_start_time": "reused-old-process-start-token",
        }), encoding="utf-8")
        orig_ident = getattr(updates, "_process_identity", None)
        assert callable(orig_ident), "updates must expose _process_identity for PID reuse detection"
        updates._process_identity = lambda p: "current-unrelated-process-token" if p == pid else None
        try:
            assert updates.active_loops(managed) == [], "reused PID with mismatched process_start_time must be pruned"
            assert not hb_path.exists()
        finally:
            updates._process_identity = orig_ident

        # 5. A stale heartbeat from the same live process still blocks upgrade drain.
        process_start = updates._process_identity(pid)
        assert process_start, "live process identity must be available for stale-heartbeat check"
        now = time.time()
        hb_path.write_text(json.dumps({
            "pid": pid,
            "slug": "org/slow-live",
            "release": "v0.1.0",
            "active_chains": 2,
            "draining": True,
            "updated_at": int(now) - updates.LOOP_HEARTBEAT_TTL - 1,
            "process_start_time": process_start,
        }), encoding="utf-8")
        live = updates.active_loops(managed, now=now)
        assert len(live) == 1 and live[0]["active_chains"] == 2, live
        assert updates.total_active_chains(managed) == 2

        # 6. A freshly registered live loop heartbeat stays active.
        updates.register_loop(managed, pid=pid, slug="org/live", release="v0.1.0", active_chains=2, draining=True)
        live = updates.active_loops(managed)
        assert len(live) == 1 and live[0]["slug"] == "org/live" and live[0]["active_chains"] == 2, live
        assert updates.total_active_chains(managed) == 2
        updates.unregister_loop(managed, pid)
        assert updates.active_loops(managed) == []
    print("upgrade stale heartbeat: expired/corrupt/reused-pid pruning and live retention: ok")


if __name__ == "__main__":
    main()
