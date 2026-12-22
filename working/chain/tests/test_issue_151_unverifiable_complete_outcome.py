"""A completed run record must agree with its durable process outcome."""
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery


def test_complete_record_without_exit_outcome_is_not_success(tmp_path):
    command = ["agent", "--run"]
    version = hashlib.sha256("\0".join(command).encode()).hexdigest()
    record = {
        "status": "complete",
        "attempt_id": "attempt-1",
        "output_start": 0,
        "instance_id": recovery.instance_id(),
        "template_version": version,
        "checkout": {"path": str(tmp_path), "head": "head"},
        "cwd": str(tmp_path),
        "recreated": False,
        "updated": 1.0,
        "agent_session": {"pid": 4242, "start": "marker"},
        "rc": 0,
    }
    (tmp_path / "run.json").write_text(json.dumps(record))
    (tmp_path / "out.jsonl").write_text('{"type":"result","subtype":"success","is_error":false}\n')

    action, recovered = recovery.prepare(tmp_path, command, tmp_path, tmp_path)

    assert action == "complete"
    assert recovered["rc"] != 0
