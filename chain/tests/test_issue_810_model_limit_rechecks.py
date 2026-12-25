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
import shared_steps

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
