"""Lock visibility must never grant control over a running chain."""

import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_CHAIN_CONFIG", str(ROOT / "chain/tests/test-config.toml"))
    monkeypatch.setenv("KIT_WORK", str(tmp_path))
    # Bound the previous implementation's acknowledgement wait in red runs.
    monkeypatch.setenv("PR_CHAIN_REQUEST_TIMEOUT", "0")
    loader = importlib.machinery.SourceFileLoader("board_read_only", str(ROOT / "bin/pr-chain-board"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    module.WORK = tmp_path
    monkeypatch.setattr(module, "_pid_alive", lambda pid: str(pid) in {"10001", "10002"})

    def forbid_signal(*args):
        raise AssertionError(f"the board attempted to signal a process: {args}")

    monkeypatch.setattr(module.os, "kill", forbid_signal)
    monkeypatch.setattr(module.os, "killpg", forbid_signal)
    return module


def post(board, body, suffix=""):
    """Exercise the real HTTP dispatch without starting the board or binding a port."""
    encoded = json.dumps(body).encode()
    statuses = []
    handler = SimpleNamespace(
        path=f"/api/pr/1580/lock{suffix}",
        headers={"Content-Type": "application/json", "Content-Length": str(len(encoded))},
        rfile=io.BytesIO(encoded),
        wfile=io.BytesIO(),
        send_error=lambda status, *args: statuses.append(status),
        send_response=statuses.append,
        send_header=lambda *args: None,
        end_headers=lambda: None,
    )
    board.H.do_POST(handler)
    return statuses


def snapshot(work):
    return {str(path.relative_to(work)): path.read_bytes() for path in work.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    "scenario,metadata",
    [
        ("ignores-sigterm", {"agent-pid": "10002", "agent-pgid": "10002"}),
        ("pid-before-pgid", {"agent-pid": "10002"}),
        ("popen-before-registration", {}),
        ("detached-child", {"agent-pgid": "10002"}),
        ("spawns-on-sigterm", {"agent-pid": "10002", "agent-pgid": "10002"}),
        ("spawns-and-exits-on-sigterm", {"agent-pid": "10002", "agent-pgid": "10002"}),
        ("double-fork-adopted", {"agent-pid": "10002", "subreaper": "10001"}),
        ("exited-agent-with-orphan", {"agent-pid": "999999999", "subreaper": "10001"}),
    ],
)
def test_stop_is_unavailable_at_every_agent_lifecycle_boundary(board, scenario, metadata):
    lock = board.WORK / "locks/1580"
    lock.mkdir(parents=True)
    for name, value in {"pid": "10001", **metadata}.items():
        (lock / name).write_text(value)
    claim = board.WORK / "claims/1580"
    claim.mkdir(parents=True)
    (claim / "pid").write_text("10001")
    before = snapshot(board.WORK)

    assert post(board, {"action": "stop", "confirmed": True}) == [404], scenario
    assert snapshot(board.WORK) == before, scenario


@pytest.mark.parametrize("action", ["message", "save"])
@pytest.mark.parametrize("suffix", ["", "/", "?fresh=1"])
def test_requests_cannot_be_queued_or_reported_delivered(board, action, suffix):
    lock = board.WORK / "locks/1580"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("10001")
    (lock / "agent-pid").write_text("10002")
    (lock / "request.json").write_text('{"message": "existing unread request"}')
    before = snapshot(board.WORK)

    first = post(board, {"action": action, "message": "first request"}, suffix)
    second = post(board, {"action": action, "message": "second request"}, suffix)

    assert first == second == [404]
    assert snapshot(board.WORK) == before
    assert not (lock / "requests").exists()
    assert not (lock / "acknowledgements").exists()


def test_status_reads_preserve_stale_locks_and_claims(board):
    lock = board.WORK / "locks/1580"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("999999999")
    (lock / "agent-pid").write_text("10002")
    claim = board.WORK / "claims/1580"
    claim.mkdir(parents=True)
    (claim / "pid").write_text("10001")
    before = snapshot(board.WORK)

    assert board.lock_info(1580)["locked"] is True
    assert snapshot(board.WORK) == before
    (claim / "pid").write_text("999999999")
    before = snapshot(board.WORK)
    assert board.lock_info(1580)["locked"] is False
    assert snapshot(board.WORK) == before


def test_pr_page_offers_lock_visibility_without_control_buttons():
    page = (ROOT / "chain/board/prs.html").read_text()
    assert "p.lock?.locked" in page
    assert "d.lock?.locked" in page
    for control in ("Stop now", "Save work and stop", "Custom message", "lockAction", "/lock`"):
        assert control not in page


def test_pr_lock_notice_precedes_the_long_attention_content():
    page = (ROOT / "chain/board/prs.html").read_text()
    assert page.index("PR lock active") < page.index("${attn(d)}")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
