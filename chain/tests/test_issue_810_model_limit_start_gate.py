"""A quota writer blocks new command starts while admitted attempts finish (#810)."""
import atexit
import importlib.machinery
import importlib.util
import json
import math
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from typing import ClassVar

import fixture_config
import pytest

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="limit-start-gate--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("prchain810startgate", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

pc.LIM["daily_token_cap"] = math.inf
pc.DRY = False
pc.PROVIDERS_FILE.write_text(json.dumps({}))
commands = json.loads(pc.COMMANDS_FILE.read_text())
commands["commands"] = {"solo": "fake-solo <brief.md>"}
pc.COMMANDS_FILE.write_text(json.dumps(commands))


def test_quota_writer_blocks_new_start_while_existing_attempt_finishes(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc, "provider_for_model", lambda _model: (None, None))
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)
    monkeypatch.setattr(pc.config, "make_stage_home", lambda: tmp_path)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: None)

    incumbent_started = Event()
    release_incumbent = Event()
    quota_writer_waiting = Event()
    later_started = Event()
    quota_thread = [None]

    def attempt(_role, _model, _brief, _cwd, outdir, pr, *_args, **_kwargs):
        if pr == "incumbent":
            incumbent_started.set()
            assert release_incumbent.wait(timeout=3)
            return {"rc": 0}
        if pr == "quota":
            quota_thread[0] = get_ident()
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1}
        later_started.set()
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    real_start_lock = pc.model_start_lock

    @contextmanager
    def watched_start_lock(model, *, exclusive=False, hold_intent=False):
        with real_start_lock(model, exclusive=exclusive, hold_intent=hold_intent) as acquire_exclusive:
            def watched_upgrade():
                if get_ident() == quota_thread[0]:
                    quota_writer_waiting.set()
                acquire_exclusive()

            yield watched_upgrade

    monkeypatch.setattr(pc, "model_start_lock", watched_start_lock)
    model = pc.resolve_cmd("cmd:solo")

    with ThreadPoolExecutor(max_workers=3) as pool:
        incumbent = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, work / "incumbent", "incumbent")
        assert incumbent_started.wait(timeout=2)
        quota = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, work / "quota", "quota")
        assert quota_writer_waiting.wait(timeout=2)
        later = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, work / "later", "later")
        started_during_pause_handoff = later_started.wait(timeout=0.5)
        release_incumbent.set()
        assert incumbent.result(timeout=3)["rc"] == 0
        with pytest.raises(pc.ModelLimit):
            quota.result(timeout=3)
        if started_during_pause_handoff:
            later.result(timeout=3)
        else:
            with pytest.raises(pc.ModelLimit):
                later.result(timeout=3)

    assert not started_during_pause_handoff, "a new stage started while the quota writer waited for an active run"


def test_stage_paused_before_launch_rechecks_after_quota_pause_is_saved(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", work / "model-limits.json")
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc, "provider_for_model", lambda _model: (None, None))
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)

    later_at_home, release_later = Event(), Event()
    pause_saved, later_started = Event(), Event()
    home_calls = [0]
    starts = []

    def make_home():
        home_calls[0] += 1
        if home_calls[0] == 1:
            later_at_home.set()
            assert release_later.wait(timeout=3)
        return tmp_path

    monkeypatch.setattr(pc.config, "make_stage_home", make_home)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: None)
    real_write = pc.write_model_limits

    def record_pause(rows):
        real_write(rows)
        if "solo" in rows and rows["solo"].get("next_check", 0) > pc.limit_now():
            pause_saved.set()

    monkeypatch.setattr(pc, "write_model_limits", record_pause)

    def attempt(_role, _model, _brief, _cwd, outdir, pr, *_args, **_kwargs):
        starts.append(pr)
        if pr == "quota":
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1}
        later_started.set()
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_agent", attempt)
    model = pc.resolve_cmd("cmd:solo")
    with ThreadPoolExecutor(max_workers=2) as pool:
        later = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "later", "later")
        assert later_at_home.wait(timeout=3)
        quota = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "quota", "quota")
        assert pause_saved.wait(timeout=3), "quota pause was not persisted"
        release_later.set()
        started_after_pause = later_started.wait(timeout=2)
        if started_after_pause:
            later.result(timeout=3)
        else:
            with pytest.raises(pc.ModelLimit):
                later.result(timeout=3)
        with pytest.raises(pc.ModelLimit):
            quota.result(timeout=3)

    assert not started_after_pause, f"a stage started after the quota pause was saved: {starts}"


def test_native_agent_path_checks_pause_at_shared_worker_launch(monkeypatch, tmp_path):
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
    monkeypatch.setattr(pc, "runner", lambda _model: ("fixture", "fixture"))
    monkeypatch.setattr(pc, "stage_tmp_env", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(pc.config, "stage_env", lambda **_kwargs: {})

    later_ready, release_later = Event(), Event()
    pause_saved, later_started = Event(), Event()

    def record_pause(rows):
        pc.write_json_atomic(pc.MODEL_LIMITS, rows, indent=1)
        if "solo" in rows and rows["solo"].get("next_check", 0) > pc.limit_now():
            pause_saved.set()

    monkeypatch.setattr(pc, "write_model_limits", record_pause)

    def shared_run(_role, _model, _brief, _cwd, outdir, pr, _home, _profile, _env, _prompt,
                   *, start_guard=None, **_options):
        if pr == "later":
            later_ready.set()
            assert release_later.wait(timeout=3)
        release_start = start_guard() if start_guard is not None else None
        if release_start is not None:
            release_start()
        if pr == "quota":
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "err.txt").write_text("You've hit your usage limit.\n")
            return {"rc": 1}
        later_started.set()
        return {"rc": 0}

    monkeypatch.setattr(pc, "_run_shared_agent", shared_run)
    model = pc.resolve_cmd("cmd:solo")
    with ThreadPoolExecutor(max_workers=2) as pool:
        later = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "later", "later")
        assert later_ready.wait(timeout=3)
        quota = pool.submit(pc.run_agent, "review", model, "brief", tmp_path, tmp_path / "quota", "quota")
        assert pause_saved.wait(timeout=3), "quota pause was not persisted"
        release_later.set()
        started_after_pause = later_started.wait(timeout=2)
        if started_after_pause:
            later.result(timeout=3)
        else:
            with pytest.raises(pc.ModelLimit):
                later.result(timeout=3)
        with pytest.raises(pc.ModelLimit):
            quota.result(timeout=3)

    assert not started_after_pause, "the native shared-worker path launched after the pause was saved"


def test_model_limit_from_shared_worker_launch_gate_propagates(monkeypatch, tmp_path):
    import shared_worker

    work = tmp_path / "work"
    work.mkdir()
    outdir = work / "run"
    outdir.mkdir()
    brief = outdir / "brief.md"
    brief.write_text("hello\n")
    limits = work / "model-limits.json"
    limits.write_text("{}")
    monkeypatch.setattr(pc, "WORK", work)
    monkeypatch.setattr(pc, "MODEL_LIMITS", limits)
    monkeypatch.setattr(pc, "CFG", SimpleNamespace(runner={"type": "host"}, supervised_controls=False,
                                                    recover_runs=False, ui_frontend_dir=None, ui_build_dirs=()))
    monkeypatch.setattr(pc, "cfg_snapshot", dict)
    monkeypatch.setattr(pc, "provider_for_model", lambda _model: (None, None))
    monkeypatch.setattr(pc, "runner", lambda _model: ("cmd", "solo"))
    monkeypatch.setattr(pc, "issue_budget_check", lambda *_args: None)
    monkeypatch.setattr(pc, "cap_stop", lambda *_args: None)
    monkeypatch.setattr(pc, "ledger", lambda **_kwargs: None)
    monkeypatch.setattr(pc, "agent_cmd", lambda *_args, **_kwargs: ["/bin/true"])
    monkeypatch.setattr(pc, "readonly_agent_command", lambda _role, cmd, _outdir, **_kwargs: cmd)
    monkeypatch.setattr(pc.config, "profile_for_stage", lambda _role: None)
    monkeypatch.setattr(pc.config, "make_stage_home", lambda: tmp_path)
    monkeypatch.setattr(pc.config, "remove_stage_home", lambda _home: None)
    monkeypatch.setattr(pc.config, "stage_env", lambda **_kwargs: {})

    class Sandbox:
        command: ClassVar[list[str]] = ["/bin/true"]
        argv: ClassVar[list[str]] = ["/bin/true"]
        env: ClassVar[dict[str, str]] = {}
        pass_fds = ()
        cwd = str(tmp_path)
        _inside_cwd = str(tmp_path)
        workspace_root = tmp_path
        workspace_git_root = None
        workspace_mount = SimpleNamespace(writable=False)

        def copied_path(self, path):
            return Path(path)

        def rewrite(self, text):
            return text

        def close(self):
            pass

    def corrupt_after_outer_gate(*_args, **_kwargs):
        limits.write_text("{broken")
        return Sandbox()

    monkeypatch.setattr(shared_worker, "isolated_command", corrupt_after_outer_gate)
    monkeypatch.setattr(shared_worker, "current_runner_supported", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(pc.LIM, "daily_token_cap", math.inf)

    try:
        result = pc.run_agent("ui", pc.resolve_cmd("cmd:solo"), brief, tmp_path, outdir, 811, allow_fallback=False)
    except pc.ModelLimit:
        return

    pytest.fail(f"launch gate ModelLimit was swallowed; got rc={result.get('rc')} error={result.get('sandbox_error')}")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
