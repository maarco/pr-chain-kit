"""Malformed completed run records must not be reused as successful outcomes."""
import hashlib
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery


@pytest.mark.parametrize("record", [
    {"rc": False, "attempt_id": "attempt-1", "output_start": 0},
    {"rc": 0, "attempt_id": "attempt-1", "output_start": []},
    {"rc": 0, "attempt_id": [], "output_start": 0},
    {"rc": 0, "output_start": 0},
])
def test_malformed_completed_run_record_is_recreated(tmp_path, record):
    command = ["agent", "--run"]
    version = hashlib.sha256("\0".join(command).encode()).hexdigest()
    (tmp_path / "out.jsonl").write_text("[]\n")
    (tmp_path / "run.json").write_text(json.dumps({
        "status": "complete", "template_version": version, **record,
    }))

    action, recovered = recovery.prepare(tmp_path, command, tmp_path, tmp_path)

    assert action == "launch", (record, action, recovered)
    assert recovered["status"] == "starting"
    assert recovered["recreated"] is False


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q', '-p', 'no:cacheprovider']))
