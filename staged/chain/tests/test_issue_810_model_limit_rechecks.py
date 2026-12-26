"""A quota pause checks the command regularly and resumes every stage when it works (#810)."""
import atexit
import importlib.machinery
import importlib.util
import json
import math
import os
import pathlib
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace

import fixture_config
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain/tests"))
TMP = pathlib.Path(tempfile.mkdtemp(prefix="limit-rechecks--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain810rechecks", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
REAL_MODEL_LIMIT_PROBE = pc.model_limit_probe
shared_steps = importlib.import_module("shared_steps")

board_loader = importlib.machinery.SourceFileLoader("board810rechecks", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(board_loader.name, board_loader))
board_loader.exec_module(board)

pc.PROVIDERS_FILE.write_text(json.dumps({}))
commands = json.loads(pc.COMMANDS_FILE.read_text())
commands["commands"] = {"solo": "fake-solo <brief.md>"}
pc.COMMANDS_FILE.write_text(json.dumps(commands))
stage_home = TMP / "stage-home"
stage_home.mkdir()
pc.config.make_stage_home = lambda: stage_home
pc.config.remove_stage_home = lambda _path: None
pc.LIM["daily_token_cap"] = math.inf
pc.DRY = False
clock = [1_800_000_000]
pc.limit_now = lambda: clock[0]
agent_calls = []
probe_calls = []
failure = [""]


def fake_attempt(role, model, brief, cwd, outdir, pr, _home):
    agent_calls.append((role, pr))
    outdir.mkdir(parents=True, exist_ok=True)
    if failure[0]:
        (outdir / "err.txt").write_text(failure[0])
        return {"rc": 1, "secs": 1}
    return {"rc": 0, "secs": 1}


pc._run_agent = fake_attempt


def start():
    return pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "one-word brief", TMP, TMP / "run", 811)


def write_pause(since, next_check):
    pc.MODEL_LIMITS.write_text(json.dumps({"solo": {"since": since, "next_check": next_check, "until": next_check}}))


def test_quota_message_schedules_ten_minute_check_instead_of_named_time():
    named = clock[0] + 2 * 24 * 60 * 60
    message_time = time.strftime("%b %d %Y %I:%M %p", time.localtime(named))
    failure[0] = f"You've hit your usage limit. try again at {message_time}.\n"
    with pytest.raises(pc.ModelLimit):
        start()
    row = pc.model_limits()["solo"]
    assert row["since"] == clock[0]
    assert row["next_check"] == clock[0] + 10 * 60, row


def test_working_command_is_checked_then_the_stage_starts():
    failure[0] = ""
    agent_calls.clear()
    probe_calls.clear()
    write_pause(clock[0] - 600, clock[0])
    pc.model_limit_probe = lambda *args: probe_calls.append(args) or True
    assert start()["rc"] == 0
    assert len(probe_calls) == 1
    assert agent_calls == [("review", 811)]
    assert "solo" not in pc.model_limits()


def test_health_check_runs_in_a_disposable_directory(monkeypatch, tmp_path):
    stage = tmp_path / "active-stage"
    stage.mkdir()
    seen_cwds = []

    def write_during_check(role, model, brief, cwd, outdir, pr, home, profile):
        seen_cwds.append(pathlib.Path(cwd))
        (pathlib.Path(cwd) / "probe-marker").write_text("health check workspace")
        return {"rc": 0}

    monkeypatch.setattr(pc, "model_limit_probe", REAL_MODEL_LIMIT_PROBE)
    monkeypatch.setattr(pc, "_run_agent", write_during_check)
    assert pc.model_limit_probe(pc.resolve_cmd("cmd:solo"), "fix", stage, 811)
    assert seen_cwds and seen_cwds[0] != stage
    assert not (stage / "probe-marker").exists(), "the health check modified the active stage worktree"


def test_unavailable_command_schedules_another_check_without_starting_the_stage():
    agent_calls.clear()
    probe_calls.clear()
    write_pause(clock[0] - 600, clock[0])
    pc.model_limit_probe = lambda *args: probe_calls.append(args) or False
    with pytest.raises(pc.ModelLimit):
        start()
    assert len(probe_calls) == 1
    assert not agent_calls
    assert pc.model_limits()["solo"]["next_check"] == clock[0] + 10 * 60


def test_in_flight_quota_failures_keep_the_original_pause_start(monkeypatch, tmp_path):
    limits_path = tmp_path / "model-limits.json"
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    now = [clock[0]]
    monkeypatch.setattr(pc, "limit_now", lambda: now[0])
    for elapsed in (0, 120):
        now[0] = clock[0] + elapsed
        outdir = tmp_path / f"failure-{elapsed}"
        outdir.mkdir()
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        with pytest.raises(pc.ModelLimit):
            pc.model_limit_stop(SimpleNamespace(name="solo"), "review", 811, outdir)
    assert pc.model_limits()["solo"]["since"] == clock[0]


def test_concurrent_quota_pauses_keep_distinct_commands(monkeypatch, tmp_path):
    limits_path = tmp_path / "model-limits.json"
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "limit_now", lambda: clock[0])
    real_write = pc.write_json_atomic
    gate, write_lock = Event(), Lock()
    entered = 0

    def delayed_write(path, rows, **kwargs):
        nonlocal entered
        with write_lock:
            entered += 1
            if entered == 2:
                gate.set()
        gate.wait(timeout=0.2)
        real_write(path, rows, **kwargs)

    monkeypatch.setattr(pc, "write_json_atomic", delayed_write)

    def pause(name):
        outdir = tmp_path / name
        outdir.mkdir()
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        with pytest.raises(pc.ModelLimit):
            pc.model_limit_stop(SimpleNamespace(name=name), "review", f"probe-{name}", outdir)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(pause, ("alpha", "beta")))
    assert set(json.loads(limits_path.read_text())) == {"alpha", "beta"}


def test_failed_overlapping_check_does_not_restore_a_cleared_pause(monkeypatch, tmp_path):
    limits_path = tmp_path / "model-limits.json"
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "limit_now", lambda: clock[0])
    write_pause(clock[0] - 600, clock[0])
    failed_waiting, cleared = Event(), Event()
    real_write = pc.write_json_atomic

    def signal_clear(path, rows, **kwargs):
        result = real_write(path, rows, **kwargs)
        if "solo" not in rows:
            cleared.set()
        return result

    monkeypatch.setattr(pc, "write_json_atomic", signal_clear)

    def check(_model, _role, _cwd, pr):
        if pr == "failed":
            failed_waiting.set()
            assert cleared.wait(timeout=3)
            return False
        return True

    monkeypatch.setattr(pc, "model_limit_probe", check)
    proceeded = []

    def failed_check():
        try:
            pc.model_limit_stop(SimpleNamespace(name="solo"), "review", "failed")
        except pc.ModelLimit:
            return
        proceeded.append("released")

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(failed_check)
        assert failed_waiting.wait(timeout=3)
        pc.model_limit_stop(SimpleNamespace(name="solo"), "review", "passed")
        pending.result(timeout=3)
    assert proceeded == ["released"], "the successful overlapping check must release the waiting stage"
    assert "solo" not in pc.model_limits(), "a failed overlapping check restored the cleared pause"


def test_issue_build_preflight_uses_model_pause_retry_time(monkeypatch, tmp_path):
    now = time.time()
    stop = pc.ModelLimit("model command solo is out of usage")
    stop.until = now + 600
    owner = SimpleNamespace(
        kind="issue", number=921, supervisor=None,
        snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref="refs/heads/fix/issue-921-test")),
    )
    monkeypatch.setattr(pc, "current_shared_owner", lambda: owner)
    monkeypatch.setattr(pc, "STOPFILE", tmp_path / "STOP")
    monkeypatch.setattr(pc, "NO_BUILD", tmp_path / "NO_BUILD")
    monkeypatch.setattr(pc, "issue_dir", lambda _number: tmp_path / "issue")
    worktree = tmp_path / "worktree"
    monkeypatch.setattr(pc, "wt_for", lambda _directory: worktree)
    monkeypatch.setattr(pc, "issue_retry_allowed", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(pc, "main_red_infra_reason", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pc, "ledger", lambda **_kwargs: None)
    monkeypatch.setattr(pc, "issue_set", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pc, "drop_wt", lambda _worktree: None)
    monkeypatch.setitem(pc.CFG.budgets, "enabled", False)
    monkeypatch.setattr(pc.config, "SHARED_CONFIG", {
        "workflow": {"nodes": {"shared_build": {"settings": {"preflight": {"enabled": True}}}}},
    })

    def gh_json(*args, **_kwargs):
        if args[:2] == ("pr", "list"):
            return []
        return {"number": 921, "title": "test issue", "body": "body", "state": "OPEN",
                "updatedAt": "2026-12-24T00:00:00Z"}

    monkeypatch.setattr(pc, "gh_json", gh_json)
    monkeypatch.setattr(pc, "is_our_author", lambda _login: False)

    def fake_sh(*args, **_kwargs):
        output = "a" * 40 if "rev-parse" in args and any(str(arg).startswith("origin/") for arg in args) else ""
        return SimpleNamespace(stdout=output, returncode=1 if "show-ref" in args else 0)

    monkeypatch.setattr(pc, "sh", fake_sh)
    monkeypatch.setattr(pc, "make_wt", lambda path, *_args, **_kwargs: pathlib.Path(path).mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(pc, "preflight_issue", lambda *_args, **_kwargs: (_ for _ in ()).throw(stop))
    ended = {}

    def issue_end(_number, status, why, **kwargs):
        ended.update(status=status, why=why, **kwargs)
        return status

    monkeypatch.setattr(pc, "issue_end", issue_end)
    assert pc.build_issue(921, SimpleNamespace(build_model="cmd:solo")) == "BUILD-ERROR"
    assert ended["retry_at"] == stop.until


def test_shared_issue_build_wakes_at_saved_model_pause_retry_time(tmp_path):
    retry_at = int(time.time()) + 10 * 60
    work = tmp_path / "work"
    issue_dir = work / "issues" / "921"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({
        "status": "BUILD-ERROR", "why": "model command solo is out of usage", "retry_at": retry_at,
    }))
    ctx = SimpleNamespace(
        shared=SimpleNamespace(verified=True, owner=SimpleNamespace(kind="issue", number=921)),
        pc=SimpleNamespace(
            STOPFILE=tmp_path / "STOP",
            NO_BUILD=tmp_path / "NO_BUILD",
            BUILD_ERROR_COOLDOWN=15 * 60,
            WORK=work,
            build_issue=lambda *_args, **_kwargs: "BUILD-ERROR",
        ),
        a=SimpleNamespace(),
        why="",
    )
    assert shared_steps.shared_build(ctx, {}) == "build_error"
    assert ctx.shared.build_error_retry_at == retry_at


def test_shared_scout_propagates_model_limit(monkeypatch):
    class Authority:
        def read(self, _resource):
            return None

        def acquire(self, *_args, **_kwargs):
            return object()

        def verify_after_delay(self, *_args, **_kwargs):
            return True

    monkeypatch.setattr(shared_steps, "_settings", lambda _ctx: {"max_issues_per_run": 1})
    monkeypatch.setattr(shared_steps, "_authority", lambda _ctx: Authority())
    monkeypatch.setattr(shared_steps, "_resource", lambda *_args: "repo")
    monkeypatch.setattr(shared_steps, "_run_identity", lambda _ctx: ("env", "run"))
    monkeypatch.setattr(shared_steps, "_activate", lambda *_args: None)

    def quota(_args):
        raise pc.ModelLimit("solo is out of usage")

    missing = pathlib.Path("/missing-pr-chain-scout-probe")
    ctx = SimpleNamespace(pc=SimpleNamespace(DRY=False, STOPFILE=missing, NO_BUILD=missing, scout=quota),
                          shared=SimpleNamespace(verification_delay=0), a=SimpleNamespace(scout_max=None), why="")
    monkeypatch.setattr(ctx.pc, "ModelLimit", pc.ModelLimit, raising=False)
    with pytest.raises(pc.ModelLimit):
        shared_steps.shared_scout(ctx, {})


def test_status_shows_pause_start_and_next_check():
    write_pause(clock[0] - 600, clock[0] + 600)
    line = pc.model_limit_lines()[0]
    assert f"since {pc.limit_clock(clock[0] - 600)}" in line, line
    assert f"next check {pc.limit_clock(clock[0] + 600)}" in line, line


def test_unreadable_model_limit_state_blocks_agent_start(monkeypatch, tmp_path):
    path = tmp_path / "model-limits.json"
    path.write_text("{corrupt")
    monkeypatch.setattr(pc, "MODEL_LIMITS", path)
    failure[0] = ""
    agent_calls.clear()
    with pytest.raises(pc.ModelLimit):
        start()
    assert not agent_calls, "an unreadable pause file must not let a stage start"


def test_unreadable_pause_state_is_visible_in_status_and_board(monkeypatch, tmp_path):
    path = tmp_path / "model-limits.json"
    path.write_text("{corrupt")
    monkeypatch.setattr(pc, "MODEL_LIMITS", path)
    assert pc.model_limit_lines() == ["model pause state is unreadable; agent starts are blocked"]
    board_work = tmp_path / "board-work"
    board_work.mkdir()
    (board_work / "model-limits.json").write_text(path.read_text())
    monkeypatch.setattr(board, "WORK", board_work)
    assert board.model_limit_rows() == [{"error": "Model pause state is unreadable; agent starts are blocked"}]


def test_malformed_pause_row_blocks_agent_start(monkeypatch, tmp_path):
    path = tmp_path / "model-limits.json"
    path.write_text(json.dumps({"solo": {"next_check": None}}))
    monkeypatch.setattr(pc, "MODEL_LIMITS", path)
    failure[0] = ""
    agent_calls.clear()
    with pytest.raises(pc.ModelLimit):
        start()
    assert not agent_calls, "an unknown pause row must not let a stage start"


def test_board_state_exposes_active_model_limit(monkeypatch):
    write_pause(clock[0] - 600, clock[0] + 600)
    work = TMP / "board-work"
    work.mkdir()
    (work / "model-limits.json").write_text(pc.MODEL_LIMITS.read_text())
    monkeypatch.setattr(board, "WORK", work)
    monkeypatch.setattr(board, "refresh_pick", lambda: None)
    monkeypatch.setattr(board.shared_activity, "live_runs", lambda _work: [])
    monkeypatch.setattr(board, "_procs", list)
    monkeypatch.setattr(board.procs, "proc_cwds", lambda own_only=True: {})
    monkeypatch.setattr(board.github, "paused_until", lambda: None)
    monkeypatch.setattr(board, "spend", lambda *_args: {
        "today": 0, "today_usd": None, "today_runs": 0, "today_missing": 0,
        "by_end": {}, "by_end_usd": {},
    })
    monkeypatch.setattr(board, "ledger_rows", list)
    monkeypatch.setattr(board, "read_threads", lambda: 1)
    state = board.state()
    assert state["model_limits"] == [{
        "command": "solo",
        "since": pc.limit_clock(clock[0] - 600),
        "next_check": pc.limit_clock(clock[0] + 600),
    }]
    assert "model_limits" in board.PAGE


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
