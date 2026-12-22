"""Oversized saved PIDs are treated as dead by process and updater liveness checks."""
import json
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load_modules():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from chain import procs
    from pr_chain_kit import updates
    return procs, updates


def main():
    procs, updates = _load_modules()
    assert procs.pid_alive("9" * 100) is False
    assert procs.pid_alive("9" * 5000) is False

    with tempfile.TemporaryDirectory(prefix="oversized-pid-") as work:
        root = pathlib.Path(work) / "managed"
        (root / "bin").mkdir(parents=True)
        (root / "bin" / "pr-chain").touch()
        (root / "current").symlink_to("releases/v1")
        heartbeat = root / "state" / "loops" / "1.json"
        heartbeat.parent.mkdir(parents=True)
        heartbeat.write_text(json.dumps({"pid": 10**100, "updated_at": time.time()}))

        assert updates.active_loops(root) == []
        assert not heartbeat.exists()

    print("oversized saved PID handling: PASS")


if __name__ == "__main__":
    main()
