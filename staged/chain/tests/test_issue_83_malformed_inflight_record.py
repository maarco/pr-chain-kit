"""Malformed in-flight metadata must never turn a stored exit into success."""
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery


def test_malformed_inflight_output_boundary_is_recreated(tmp_path):
    command = ["agent", "--run"]
    version = hashlib.sha256("\0".join(command).encode()).hexdigest()
    attempt = "attempt-1"
    (tmp_path / "run.json").write_text(json.dumps({
        "status": "running",
        "attempt_id": attempt,
        "output_start": [],
        "instance_id": recovery.instance_id(),
        "template_version": version,
        "checkout": {"path": str(tmp_path), "head": "head"},
        "cwd": str(tmp_path),
        "recreated": False,
        "updated": 1.0,
        "agent_session": {"pid": 4242, "start": "marker"},
    }))
    (tmp_path / "exit.json").write_text(json.dumps({"attempt_id": attempt, "rc": 0}))
    (tmp_path / "out.jsonl").write_text('{"type":"result","subtype":"success","is_error":false}\n')

    action, recovered = recovery.prepare(tmp_path, command, tmp_path, tmp_path)

    assert action == "launch", (action, recovered)
    assert recovered["recreated"] is True
    assert recovered["output_start"] == len((tmp_path / "out.jsonl").read_bytes())
