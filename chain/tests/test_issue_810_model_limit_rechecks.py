"""A quota pause checks the command regularly and resumes every stage when it works (#810)."""
import atexit
import builtins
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
from collections import defaultdict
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
chain_engine = importlib.import_module("chain_engine")
chain_steps = importlib.import_module("chain_steps")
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


def test_probe_directory_creation_error_keeps_stage_in_model_limit(monkeypatch):
    agent_calls.clear()
    pc.MODEL_LIMITS.parent.mkdir(parents=True, exist_ok=True)
    write_pause(clock[0] - 600, clock[0])

    def denied(*_args, **_kwargs):
        raise PermissionError("cannot create disposable health-check directory")

    monkeypatch.setattr(pc.tempfile, "mkdtemp", denied)
    with pytest.raises(pc.ModelLimit):
        start()
    assert not agent_calls
    assert pc.model_limits()["solo"]["next_check"] == clock[0] + 10 * 60


def test_expired_pause_does_not_launch_health_check_after_daily_token_cap(monkeypatch):
    pc.MODEL_LIMITS.parent.mkdir(parents=True, exist_ok=True)
    write_pause(clock[0] - 600, clock[0])
    starts = []

    def fake_probe(role, model, brief, cwd, outdir, pr, home, profile=None):
        starts.append((role, pr))
        return {"rc": 0}

    def cap_reached():
        raise SystemExit("daily token cap reached")

    monkeypatch.setitem(pc.LIM, "daily_token_cap", 0)
    monkeypatch.setattr(pc, "_run_agent", fake_probe)
    monkeypatch.setattr(pc, "model_limit_probe", REAL_MODEL_LIMIT_PROBE)
    monkeypatch.setattr(pc, "check_daily_token_cap", cap_reached)
    with pytest.raises(SystemExit, match="daily token cap reached"):
        start()
    assert starts == [], f"health check agent started before daily cap check: {len(starts)} call(s)"


def test_fallback_health_check_respects_cap_reached_by_primary(monkeypatch):
    pc.MODEL_LIMITS.parent.mkdir(parents=True, exist_ok=True)
    pc.MODEL_LIMITS.write_text(json.dumps({
        "backup": {"since": clock[0] - 600, "next_check": clock[0], "until": clock[0]},
    }))
    calls = []
    checks = []

    def resolve(command):
        return SimpleNamespace(name=command.removeprefix("cmd:"))

    def provider_for(model):
        if model.name == "solo":
            return "primary", {"fallbacks": ["backup"]}
        return "backup", {}

    def fake_attempt(role, model, brief, cwd, outdir, pr, home, profile=None, **kwargs):
        calls.append(model.name)
        if model.name == "solo":
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1}
        return {"rc": 0}

    def check_cap():
        checks.append(True)
        if len(checks) == 3:
            raise SystemExit("daily token cap reached")

    monkeypatch.setitem(pc.LIM, "daily_token_cap", 1)
    monkeypatch.setattr(pc, "configured_providers", lambda: {"backup": {"command": "cmd:backup"}})
    monkeypatch.setattr(pc, "provider_for_model", provider_for)
    monkeypatch.setattr(pc, "resolve_cmd", resolve)
    monkeypatch.setattr(pc, "_run_agent", fake_attempt)
    monkeypatch.setattr(pc, "model_limit_probe", REAL_MODEL_LIMIT_PROBE)
    monkeypatch.setattr(pc, "check_daily_token_cap", check_cap)
    with pytest.raises(SystemExit, match="daily token cap reached"):
        pc.run_agent("review", resolve("cmd:solo"), "brief", TMP, TMP / "fallback-run", 812)
    assert calls == ["solo"], f"fallback health check started after the primary reached the cap: {calls}"


def test_fallback_health_probe_stops_when_primary_probe_reaches_cap(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    now = clock[0]
    monkeypatch.setattr(pc, "limit_now", lambda: now)
    pc.MODEL_LIMITS.write_text(json.dumps({
        name: {"since": now - 600, "next_check": now, "until": now}
        for name in ("solo", "backup")
    }))
    monkeypatch.setitem(pc.LIM, "daily_token_cap", 1)
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc, "provider_for_model", lambda model: ("primary", {"fallbacks": ["backup"]})
                        if model.name == "solo" else ("backup", {}))
    monkeypatch.setattr(pc, "configured_providers", lambda: {"backup": {"command": "cmd:backup"}})
    monkeypatch.setattr(pc, "resolve_cmd", lambda value: SimpleNamespace(name=value.removeprefix("cmd:")))
    cap_reached, probes = [False], []

    def check_cap():
        if cap_reached[0]:
            raise SystemExit("daily token cap reached")

    def failed_probe(model, *_args):
        probes.append(model.name)
        if model.name == "solo":
            cap_reached[0] = True
        return False

    monkeypatch.setattr(pc, "check_daily_token_cap", check_cap)
    monkeypatch.setattr(pc, "model_limit_probe", failed_probe)
    with pytest.raises(SystemExit, match="daily token cap reached"):
        pc.run_agent("review", SimpleNamespace(name="solo"), "brief", tmp_path, tmp_path / "run", 811)
    assert probes == ["solo"], f"fallback health check started after the primary reached the cap: {probes}"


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


def test_quota_pause_write_error_still_blocks_other_pr(monkeypatch, tmp_path):
    limits_path = tmp_path / "model-limits.json"
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "limit_now", lambda: clock[0])
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    calls = []

    def attempt(_role, _model, _brief, _cwd, outdir, pr, *_args, **_kwargs):
        calls.append(pr)
        outdir.mkdir(parents=True, exist_ok=True)
        if pr == 811:
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1, "secs": 1}
        return {"rc": 0, "secs": 1}

    monkeypatch.setattr(pc, "_run_agent", attempt)

    real_write = pc.write_json_atomic

    def denied(path, *args, **kwargs):
        if pathlib.Path(path) == limits_path:
            raise PermissionError("pause registry is read-only")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(pc, "write_json_atomic", denied)
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, tmp_path / "first", 811)

    monkeypatch.setattr(pc, "write_json_atomic", real_write)
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, tmp_path / "second", 812)
    assert calls == [811], f"a later PR started after the pause registry write failed: {calls}"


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


def test_same_command_agent_attempts_can_overlap(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "WORK", tmp_path)
    monkeypatch.setattr(pc, "MODEL_LIMITS", tmp_path / "model-limits.json")
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    active = [0]
    peak = [0]
    mutex = Lock()
    second_entered = Event()

    def attempt(*_args, **_kwargs):
        with mutex:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            if active[0] > 1:
                second_entered.set()
        second_entered.wait(timeout=0.25)
        time.sleep(0.03)
        with mutex:
            active[0] -= 1
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    model = pc.resolve_cmd("cmd:solo")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(pc.run_agent, "review", model, "brief", tmp_path,
                               tmp_path / f"run-{index}", index) for index in (1, 2)]
        [future.result(timeout=2) for future in futures]
    assert peak[0] == 2, f"same-command stages serialized: peak active attempts={peak[0]}"


def test_quota_result_blocks_a_new_start_until_the_pause_is_saved(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    limits_path = work / "model-limits.json"
    quota_dir = tmp_path / "quota-run"
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc, "provider_for_model", lambda _model: (None, None))
    quota_detected, release_quota = Event(), Event()
    second_started = Event()
    starts = []

    def attempt(_role, _model, _brief, _cwd, outdir, pr, *_args, **_kwargs):
        starts.append(pr)
        if pr == "quota":
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1}
        second_started.set()
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    real_quota_output = pc._quota_output

    def hold_after_quota_detection(outdir):
        matched = real_quota_output(outdir)
        if outdir == quota_dir and matched:
            quota_detected.set()
            assert release_quota.wait(timeout=3)
        return matched

    monkeypatch.setattr(pc, "_quota_output", hold_after_quota_detection)
    model = pc.resolve_cmd("cmd:solo")
    with ThreadPoolExecutor(max_workers=2) as pool:
        quota = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, quota_dir, "quota")
        assert quota_detected.wait(timeout=3)
        later = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "later-run", "later")
        started_before_save = second_started.wait(timeout=0.5)
        release_quota.set()
        with pytest.raises(pc.ModelLimit):
            quota.result(timeout=3)
        if started_before_save:
            later.result(timeout=3)
        else:
            with pytest.raises(pc.ModelLimit):
                later.result(timeout=3)

    assert not started_before_save, "a new stage started after quota output but before the pause was saved"
    assert starts == ["quota"], starts


def test_new_start_waits_for_quota_pause_after_agent_result(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc, "provider_for_model", lambda _model: (None, None))
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)
    monkeypatch.setattr(pc.config, "make_stage_home", lambda: tmp_path)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: None)
    result_seen, release_result = Event(), Event()
    second_started = Event()

    class DelayedQuotaResult(dict):
        delayed = False

        def get(self, key, default=None):
            if key == "rc" and not self.delayed:
                self.delayed = True
                result_seen.set()
                assert release_result.wait(timeout=3)
            return super().get(key, default)

    def attempt(_role, _model, _brief, _cwd, outdir, pr, *_args, **_kwargs):
        if pr == "quota":
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return DelayedQuotaResult(rc=1)
        second_started.set()
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    model = SimpleNamespace(name="solo")
    with ThreadPoolExecutor(max_workers=2) as pool:
        quota = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "quota", "quota")
        assert result_seen.wait(timeout=3)
        later = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "later", "later")
        started_before_save = second_started.wait(timeout=0.5)
        release_result.set()
        with pytest.raises(pc.ModelLimit):
            quota.result(timeout=3)
        if started_before_save:
            later.result(timeout=3)
        else:
            with pytest.raises(pc.ModelLimit):
                later.result(timeout=3)

    assert not started_before_save, "new stage started after quota result but before pause save"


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


def test_later_success_clears_pause_after_overlapping_failure(monkeypatch, tmp_path):
    limits_path = tmp_path / "model-limits.json"
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "limit_now", lambda: clock[0])
    write_pause(clock[0] - 600, clock[0])
    failed_entered, passed_entered = Event(), Event()
    release_failed, release_passed = Event(), Event()

    def check(_model, _role, _cwd, pr):
        if pr == "failed":
            failed_entered.set()
            assert release_failed.wait(timeout=3)
            return False
        passed_entered.set()
        assert release_passed.wait(timeout=3)
        return True

    monkeypatch.setattr(pc, "model_limit_probe", check)

    def run(pr):
        try:
            pc.model_limit_stop(SimpleNamespace(name="solo"), "review", pr)
        except pc.ModelLimit:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        failed = pool.submit(run, "failed")
        passed = pool.submit(run, "passed")
        assert failed_entered.wait(timeout=3) and passed_entered.wait(timeout=3)
        release_failed.set()
        assert failed.result(timeout=3) is False
        release_passed.set()
        assert passed.result(timeout=3) is True, "the successful check must release the waiting stage"
    assert "solo" not in pc.model_limits()


def test_stale_successful_check_cannot_clear_a_new_quota_pause(monkeypatch, tmp_path):
    limits_path = tmp_path / "model-limits.json"
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "WORK", tmp_path)
    monkeypatch.setattr(pc, "limit_now", lambda: clock[0])
    limits_path.write_text(json.dumps({
        "solo": {"since": clock[0] - 600, "next_check": clock[0], "until": clock[0], "revision": 1},
    }))
    stale_entered, release_stale = Event(), Event()

    def check(_model, _role, _cwd, pr):
        if pr == "stale":
            stale_entered.set()
            assert release_stale.wait(timeout=3)
        return True

    monkeypatch.setattr(pc, "model_limit_probe", check)

    with ThreadPoolExecutor(max_workers=1) as pool:
        stale = pool.submit(pc.model_limit_stop, SimpleNamespace(name="solo"), "review", "stale")
        assert stale_entered.wait(timeout=3)
        pc.model_limit_stop(SimpleNamespace(name="solo"), "review", "clear")
        outdir = tmp_path / "new-quota"
        outdir.mkdir()
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        with pytest.raises(pc.ModelLimit):
            pc.model_limit_stop(SimpleNamespace(name="solo"), "review", "quota", outdir)
        release_stale.set()
        with pytest.raises(pc.ModelLimit):
            stale.result(timeout=3)

    assert "solo" in pc.model_limits(), "a stale successful check cleared a new quota pause"


def test_quota_pause_write_waits_for_an_agent_start_in_progress(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)
    monkeypatch.setattr(pc.config, "make_stage_home", lambda: tmp_path)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: None)
    monkeypatch.setattr(pc, "provider_for_model", lambda _model: (None, None))
    attempt_entered, release_attempt = Event(), Event()
    pause_started, pause_saved = Event(), Event()
    order = []

    def attempt(_role, _model, _brief, _cwd, _outdir, _pr, *_args, **_kwargs):
        attempt_entered.set()
        assert release_attempt.wait(timeout=3)
        order.append("agent started")
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    outdir = tmp_path / "concurrent-quota"
    outdir.mkdir()
    (outdir / "err.txt").write_text("You've hit your usage limit.\n")

    def record_quota():
        pause_started.set()
        try:
            pc.model_limit_stop(SimpleNamespace(name="solo"), "review", "other-pr", outdir)
        except pc.ModelLimit:
            pass
        order.append("pause saved")
        pause_saved.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(
            pc.run_agent, "review", SimpleNamespace(name="solo"), "brief", tmp_path, tmp_path / "run", 811
        )
        assert attempt_entered.wait(timeout=3)
        paused = pool.submit(record_quota)
        assert pause_started.wait(timeout=3)
        assert not pause_saved.wait(timeout=1), "the pause was saved before the pending agent started"
        release_attempt.set()
        assert running.result(timeout=3)["rc"] == 0
        paused.result(timeout=3)

    assert order == ["agent started", "pause saved"], order


def test_lock_open_failure_still_stops_quota_limited_agent(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    limits_path = work / "model-limits.json"
    lock_path = work / "locks" / "model-limits"
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "STOPFILE", work / "STOP")
    monkeypatch.setattr(pc, "set_state", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    real_open = builtins.open

    def deny_lock(path, *args, **kwargs):
        if pathlib.Path(path) == lock_path:
            raise PermissionError("model pause lock cannot be opened")
        return real_open(path, *args, **kwargs)

    def quota(_role, _model, _brief, _cwd, outdir, _pr, *_args, **_kwargs):
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        return {"rc": 1}

    monkeypatch.setattr(builtins, "open", deny_lock)
    monkeypatch.setattr(pc, "_run_agent", quota)
    for pr in (811, 812):  # nothing is saved, so the next stage asks the command again and ends the same way
        with pytest.raises(pc.ModelLimit):
            pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, work / f"run-{pr}", pr)
    assert not (work / "STOP").exists(), "only a person removes STOP, but the account comes back by itself"


def test_failed_expired_primary_check_with_lock_error_uses_backup(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    limits_path = work / "model-limits.json"
    lock_path = work / "locks" / "model-limits"
    now = clock[0]
    limits_path.write_text(json.dumps({
        "solo": {"since": now - 600, "next_check": now, "until": now, "revision": 1},
    }))
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "limit_now", lambda: now)
    monkeypatch.setattr(pc, "set_state", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    monkeypatch.setattr(pc, "model_limit_probe", lambda *_args: False)
    monkeypatch.setattr(pc, "provider_for_model", lambda model: (
        ("primary", {"fallbacks": ["backup"]}) if model.name == "solo" else ("backup", {})
    ))
    monkeypatch.setattr(pc, "configured_providers", lambda: {"backup": {"command": "cmd:backup"}})
    monkeypatch.setattr(pc, "resolve_cmd", lambda command: SimpleNamespace(name=command.removeprefix("cmd:")))
    starts = []

    def attempt(_role, model, *_args, **_kwargs):
        starts.append(model.name)
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    real_open = builtins.open

    def deny_lock(path, *args, **kwargs):
        if pathlib.Path(path) == lock_path:
            raise PermissionError("model pause lock cannot be opened")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_lock)

    result = pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, tmp_path / "run", 811)

    assert result["rc"] == 0
    assert starts == ["backup"], f"the failed health check allowed the paused primary to start: {starts}"


def test_failed_expired_fallback_check_skips_to_later_backup(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    limits_path = work / "model-limits.json"
    lock_path = work / "locks" / "model-limits"
    now = clock[0]
    limits_path.write_text(json.dumps({
        "paused": {"since": now - 600, "next_check": now, "until": now, "revision": 1},
    }))
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "limit_now", lambda: now)
    monkeypatch.setattr(pc, "set_state", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    monkeypatch.setattr(pc, "model_limit_probe", lambda model, *_args: model.name != "paused")
    providers = {
        "primary": {"fallbacks": ["paused", "healthy"]},
        "paused": {"fallbacks": []},
        "healthy": {"fallbacks": []},
    }
    monkeypatch.setattr(pc, "provider_for_model", lambda model: (model.name, providers[model.name]))
    monkeypatch.setattr(pc, "configured_providers", lambda: {
        name: {"command": f"cmd:{name}"} for name in ("paused", "healthy")
    })
    monkeypatch.setattr(pc, "resolve_cmd", lambda command: SimpleNamespace(name=command.removeprefix("cmd:")))
    starts = []

    def attempt(_role, model, _brief, _cwd, outdir, _pr, *_args, **_kwargs):
        starts.append(model.name)
        if model.name == "primary":
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1}
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    real_open = builtins.open

    def deny_lock(path, *args, **kwargs):
        if pathlib.Path(path) == lock_path:
            raise PermissionError("model pause lock cannot be opened")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_lock)

    result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", tmp_path, tmp_path / "run", 812)

    assert result["rc"] == 0
    assert starts == ["primary", "healthy"], f"the failed health check allowed a paused fallback to start: {starts}"


def test_a_pause_that_cannot_be_saved_leaves_no_stop_file(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "MODEL_LIMITS", tmp_path / "model-limits.json")
    monkeypatch.setattr(pc, "STOPFILE", tmp_path / "STOP")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)

    def quota(_role, _model, _brief, _cwd, outdir, _pr, *_args, **_kwargs):
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        return {"rc": 1}

    def full(path, *_args, **_kwargs):
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr(pc, "_run_agent", quota)
    monkeypatch.setattr(pc, "write_json_atomic", full)
    monkeypatch.setattr(pc, "write_text_atomic", full)
    monkeypatch.setattr(pc, "set_state", lambda *_args, **_kwargs: None)
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, tmp_path / "run", 811)
    assert not (tmp_path / "STOP").exists(), "only a person removes STOP, but the account comes back by itself"


def test_local_state_write_error_does_not_replace_model_limit(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)

    def quota(_role, _model, _brief, _cwd, outdir, _pr, *_args, **_kwargs):
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        return {"rc": 1}

    monkeypatch.setattr(pc, "_run_agent", quota)
    monkeypatch.setattr(pc, "set_state", lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("state read-only")))
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, work / "run", 811)
    assert "solo" in pc.model_limits()


def test_shared_finish_keeps_model_limit_when_local_state_write_fails(monkeypatch):
    class Authority:
        def read(self, *_args):
            return latest

        def verify(self, *_args):
            return True

        def observe_staleness(self, *_args):
            return None

        def park(self, *_args, **_kwargs):
            return None

    latest = SimpleNamespace(record=SimpleNamespace(generation="g", run_id="r", checkpoint_oid="cp"))
    supervisor = SimpleNamespace(
        checkpoint_now=lambda: SimpleNamespace(status="confirmed", checkpoint_oid="cp"),
        release=lambda: None,
    )
    owner = SimpleNamespace(kind="pr", number=921, generation="g", run_id="r", resource=object(),
                            authority=Authority(), supervisor=supervisor, snapshot=latest)
    monkeypatch.setattr(pc, "set_state", lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("read-only")))
    monkeypatch.setattr(pc, "log", lambda *_args: None)
    monkeypatch.setattr(pc, "DRY", False)
    monkeypatch.setattr(pc, "STOPFILE", pathlib.Path("/missing-model-limit-STOP"))
    monkeypatch.setattr(pc, "cap_stop", lambda _pr: None)
    monkeypatch.setattr(shared_steps, "before_node", lambda *_args: True)
    monkeypatch.setattr(shared_steps, "_visibility", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(shared_steps, "_worker_is_active", lambda *_args: True)
    monkeypatch.setattr(shared_steps, "_deactivate", lambda *_args: None)
    monkeypatch.setattr(pc, "ledger", lambda **_kwargs: None)
    monkeypatch.setitem(chain_steps.STEPS, "test_model_limit_finish", lambda *_args: (_ for _ in ()).throw(
        pc.ModelLimit("model command is out of usage")))
    ctx = SimpleNamespace(pc=pc, pr=921, a=None, limits={}, counts=defaultdict(int), why="", ended=None, node=None,
                          shared=SimpleNamespace(owner=owner, issue_number=None), external_context={})
    nodes = {"review": {"do": "test_model_limit_finish", "kind": "agent", "count": "rounds",
                        "next": {"pass": "DONE"}}}
    activity = SimpleNamespace(clear=lambda: None, update=lambda *_args: None)

    result = chain_engine._run_nodes(ctx, None, "review", nodes, {"DONE": {"group": "done"}}, activity)

    assert result == "MODEL-LIMIT", f"local state write failure changed the quota end state to {result}"
    assert ctx.counts["rounds"] == 0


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


def test_long_quota_result_is_not_lost_after_diagnostic_trailer(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "MODEL_LIMITS", tmp_path / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)

    def quota_with_trailer(_role, _model, _brief, _cwd, outdir, _pr, *_args, **_kwargs):
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "err.txt").write_text("You've hit your usage limit.\n" + "diagnostic detail " * 400)
        return {"rc": 1, "secs": 1}

    monkeypatch.setattr(pc, "_run_agent", quota_with_trailer)
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, tmp_path / "long-run", 811)
    assert "solo" in pc.model_limits()


def test_unreadable_quota_result_blocks_the_command(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "MODEL_LIMITS", tmp_path / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    outdir = tmp_path / "unreadable-run"
    err_path = outdir / "err.txt"
    real_read_text = pathlib.Path.read_text

    def quota_attempt(_role, _model, _brief, _cwd, agent_outdir, _pr, *_args, **_kwargs):
        agent_outdir.mkdir(parents=True, exist_ok=True)
        (agent_outdir / "err.txt").write_text("You've hit your usage limit.\n")
        return {"rc": 1, "secs": 1}

    def deny_error_log(path, *args, **kwargs):
        if path == err_path:
            raise PermissionError("agent error log is unreadable")
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(pc, "_run_agent", quota_attempt)
    monkeypatch.setattr(pathlib.Path, "read_text", deny_error_log)
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, outdir, 811)
    assert "solo" in pc.model_limits()


def test_stage_home_cleanup_error_does_not_mask_quota_result(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)
    monkeypatch.setattr(pc.config, "make_stage_home", lambda: home)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: (_ for _ in ()).throw(
        PermissionError("stage home cleanup denied")))

    def quota_attempt(_role, _model, _brief, _cwd, outdir, _pr, *_args, **_kwargs):
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "err.txt").write_text("You've hit your usage limit.\n")
        return {"rc": 1, "secs": 1}

    monkeypatch.setattr(pc, "_run_agent", quota_attempt)
    with pytest.raises(pc.ModelLimit):
        pc.run_agent("review", pc.resolve_cmd("cmd:solo"), "brief", tmp_path, work / "run", 811)
    assert "solo" in pc.model_limits()


def test_health_check_home_cleanup_error_keeps_pause(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    now = clock[0]
    monkeypatch.setattr(pc, "limit_now", lambda: now)
    pc.MODEL_LIMITS.write_text(json.dumps({
        "solo": {"since": now - 600, "next_check": now, "until": now, "revision": 1},
    }))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)
    monkeypatch.setattr(pc.config, "make_stage_home", lambda: home)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: (_ for _ in ()).throw(
        PermissionError("health check HOME cleanup denied")))
    monkeypatch.setattr(pc, "_run_agent", lambda *_args, **_kwargs: {"rc": 0})

    with pytest.raises(pc.ModelLimit):
        pc.model_limit_stop(pc.resolve_cmd("cmd:solo"), "review", 811, cwd=tmp_path)
    assert pc.model_limits()["solo"]["next_check"] == now + 10 * 60


def test_unreadable_pause_registry_does_not_crash_pick(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    limits_path = work / "model-limits.json"
    limits_path.write_text("{broken")
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits_path)
    monkeypatch.setattr(pc, "is_our_author", lambda _login: True)
    head = "a" * 40
    pc.set_state(811, status="MODEL-LIMIT", head=head, why="model pause state is unreadable")

    reason = pc.owner_reason({"number": 811, "headRefOid": head, "author": {"login": "owner"}}, "")

    assert reason == "model pause state is unreadable; agent starts are blocked", reason


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
