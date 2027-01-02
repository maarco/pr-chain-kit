"""A batch closes when any required active check exceeds its own run cap."""
import atexit
import importlib
import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile
import time
import types

root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain" / "tests"))
fixture_config = importlib.import_module("fixture_config")

scratch = tempfile.TemporaryDirectory(prefix="batch-active-timeout-")
atexit.register(scratch.cleanup)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(pathlib.Path(scratch.name) / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(pathlib.Path(scratch.name) / "wt")
loader = importlib.machinery.SourceFileLoader("prchain_batch_timeout_test", str(root / "bin" / "pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_batch_timeout_test", loader))
loader.exec_module(pc)


def stamp(minutes_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes_ago * 60))


def test_old_required_job_over_cap_is_not_masked_by_newer_running_job():
    assert len(pc.kit.CHECKS) >= 2
    rollup = [
        {"name": name, "status": "IN_PROGRESS", "startedAt": stamp(400 if i == 0 else 1)}
        for i, name in enumerate(pc.kit.CHECKS)
    ]
    member_head = "c" * 40
    base = "e" * 40
    batch = {
        "pr": 900,
        "commit": "a" * 40,
        "base": base,
        "branch": "merge-flow/batch",
        "opened": stamp(500),
        "heads": {"1": member_head},
        "queue": [],
        "held": [],
    }
    view = {
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": batch["commit"],
        "baseRefName": pc.CFG.branch,
        "statusCheckRollup": rollup,
    }
    pc.gh_json = lambda *args, **kwargs: view
    pc.sh = lambda *args, **kwargs: types.SimpleNamespace(
        stdout=f"{base}\n" if "rev-parse" in args else "", returncode=0
    )
    comments = []
    pc.batch_strikes = lambda *args: {"strikes": []}
    pc.batch_end = lambda current, comment, rows, red=None: (comments.append(comment), dict(current, pr=None))[1]

    after, may_plan = pc.batch_open_step(
        batch,
        {1: member_head},
        {1: {"gate_head": member_head}},
        [],
        {},
        set(),
    )

    assert after["pr"] is None
    assert may_plan is False
    assert len(comments) == 1
    cap = pc.LIM.get("batch_ci_max_minutes", 360)
    assert f"checks did not finish in {cap} min" in comments[0]


def test_running_required_job_uses_shorter_cap_before_idle_wait(monkeypatch):
    monkeypatch.setitem(pc.LIM, "ci_wait_max_minutes", 60)
    monkeypatch.setitem(pc.LIM, "batch_ci_max_minutes", 30)
    member_head = "c" * 40
    base = "e" * 40
    batch = {
        "pr": 900,
        "commit": "a" * 40,
        "base": base,
        "branch": "merge-flow/batch",
        "opened": stamp(40),
        "heads": {"1": member_head},
        "queue": [],
        "held": [],
    }
    rollup = [{"name": next(iter(pc.kit.CHECKS)), "status": "IN_PROGRESS", "startedAt": stamp(35)}]
    view = {
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": batch["commit"],
        "baseRefName": pc.CFG.branch,
        "statusCheckRollup": rollup,
    }
    monkeypatch.setattr(pc, "gh_json", lambda *args, **kwargs: view)
    monkeypatch.setattr(
        pc,
        "sh",
        lambda *args, **kwargs: types.SimpleNamespace(
            stdout=f"{base}\n" if "rev-parse" in args else "", returncode=0
        ),
    )
    comments = []
    monkeypatch.setattr(pc, "batch_strikes", lambda *args: {"strikes": []})
    monkeypatch.setattr(
        pc,
        "batch_end",
        lambda current, comment, rows, red=None: (comments.append(comment), dict(current, pr=None))[1],
    )

    after, may_plan = pc.batch_open_step(
        batch,
        {1: member_head},
        {1: {"gate_head": member_head}},
        [],
        {},
        set(),
    )

    assert after["pr"] is None
    assert may_plan is False
    assert comments == ["Closed: checks did not finish in 30 min (" + ", ".join(pc.kit.CHECKS) + "); planning again."]


def test_queued_job_without_runner_keeps_batch_open_and_reports_labels_once(monkeypatch, tmp_path):
    member_head = "c" * 40
    base = "e" * 40
    run_id = 998
    run_url = f"https://github.com/{pc.REPO}/actions/runs/{run_id}/job/9981"
    limit = pc.LIM["ci_wait_max_minutes"]
    required = list(pc.kit.CHECKS)
    rollup = [
        {"name": name, "status": "SUCCESS", "conclusion": "SUCCESS", "completedAt": stamp(limit + 10)}
        for name in required
    ]
    runner_check = next((name for name in required if name.casefold() == "ci/tests"), required[0])
    rollup = [
        {"name": name, "status": "QUEUED", "conclusion": "", "detailsUrl": run_url}
        if name == runner_check else check
        for name, check in zip(required, rollup)
    ]
    batch = {
        "pr": 900,
        "commit": "a" * 40,
        "base": base,
        "branch": "merge-flow/batch",
        "opened": stamp(limit + 10),
        "heads": {"1": member_head},
        "queue": [],
        "held": [],
    }
    view = {
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": batch["commit"],
        "baseRefName": pc.CFG.branch,
        "statusCheckRollup": rollup,
    }
    job = {
        "id": 9981,
        "name": "ci/agent-shell-sandbox-macos",
        "status": "queued",
        "runner_id": None,
        "runner_name": None,
        "labels": ["self-hosted", "macos-15"],
        "steps": [],
    }

    def gh_json(*args):
        if args[:2] == ("pr", "view"):
            return view
        if args[:1] == ("api",) and args[1].endswith(f"/actions/runs/{run_id}/jobs?per_page=100"):
            return {"jobs": [job]}
        raise AssertionError(args)

    commands = []
    comments = []
    closes = []

    def sh(*args, **_kwargs):
        commands.append(args)
        if args[:2] == ("gh", "pr") and "--body" in args:
            comments.append(args[args.index("--body") + 1])
        output = f"{base}\n" if "rev-parse" in args else ""
        return types.SimpleNamespace(stdout=output, returncode=0, stderr="")

    def batch_end(current, comment, _rows, _red=None):
        closes.append(comment)
        return dict(current, pr=None)

    monkeypatch.setattr(pc, "BATCH", tmp_path / "batch.json")
    monkeypatch.setattr(pc, "DRY", False)
    monkeypatch.setattr(pc, "gh_json", gh_json)
    monkeypatch.setattr(pc, "sh", sh)
    monkeypatch.setattr(pc, "batch_end", batch_end)

    after, may_plan = pc.batch_open_step(
        batch,
        {1: member_head},
        {1: {"gate_head": member_head}},
        [],
        {},
        set(),
    )
    again, may_plan_again = pc.batch_open_step(
        after,
        {1: member_head},
        {1: {"gate_head": member_head}},
        [],
        {},
        set(),
    )

    assert after["pr"] == 900
    assert again["pr"] == 900
    assert may_plan is False
    assert may_plan_again is False
    assert closes == []
    assert "red" not in after
    assert len(comments) == 1
    assert "ci/agent-shell-sandbox-macos" in comments[0]
    assert "macos-15" in comments[0]
    assert commands


def test_queued_jobs_api_error_past_timeout_keeps_batch_open_without_strike(monkeypatch, tmp_path):
    limit, member_head, base, run_id = pc.LIM["ci_wait_max_minutes"], "c" * 40, "e" * 40, 77
    run_url = f"https://github.com/{pc.REPO}/actions/runs/{run_id}/job/1"
    required = list(pc.kit.CHECKS)
    rollup = [
        {"name": name, "status": "SUCCESS", "conclusion": "SUCCESS", "completedAt": stamp(limit + 10)}
        for name in required
    ]
    rollup = [
        dict(check, status="QUEUED", conclusion="", detailsUrl=run_url)
        if check["name"].casefold() == "ci/tests" else check
        for check in rollup
    ]
    batch = {
        "pr": 900,
        "commit": "a" * 40,
        "base": base,
        "branch": "merge-flow/batch",
        "opened": stamp(limit + 10),
        "heads": {"1": member_head},
        "queue": [],
        "held": [],
    }
    view = {
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": batch["commit"],
        "baseRefName": pc.CFG.branch,
        "statusCheckRollup": rollup,
    }

    def gh_json(*args):
        if args[:2] == ("pr", "view"):
            return view
        raise RuntimeError("HTTP 503")

    closes, strikes = [], []
    monkeypatch.setattr(pc, "BATCH", tmp_path / "batch.json")
    monkeypatch.setattr(pc, "DRY", False)
    monkeypatch.setattr(pc, "gh_json", gh_json)
    monkeypatch.setattr(
        pc,
        "sh",
        lambda *args, **kwargs: types.SimpleNamespace(
            stdout=f"{base}\n" if "rev-parse" in args else "", returncode=0, stderr=""
        ),
    )
    monkeypatch.setattr(pc, "batch_strikes", lambda *args, **kwargs: (strikes.append(args), {"strikes": [1]})[1])
    monkeypatch.setattr(
        pc,
        "batch_end",
        lambda current, why, rows, red=None: (closes.append((why, red)), dict(current, pr=None))[1],
    )

    after, may_plan = pc.batch_open_step(batch, {1: member_head}, {1: {"gate_head": member_head}}, [], {}, set())

    assert after["pr"] == 900 and not closes and not strikes
    assert may_plan is False


def test_queued_runner_wait_comments_once_per_run_when_jobs_change(monkeypatch):
    monkeypatch.setattr(pc, "DRY", False)
    comments = []

    def sh(*args, **_kwargs):
        comments.append(args[args.index("--body") + 1])
        return types.SimpleNamespace(stdout="", returncode=0, stderr="")

    monkeypatch.setattr(pc, "sh", sh)
    monkeypatch.setattr(pc, "batch_save", lambda _batch: None)
    batch = {"pr": 900}
    first = {
        "run_id": "1777",
        "jobs": [
            {"name": "ci/mac", "labels": ["macos-15"]},
            {"name": "ci/linux", "labels": ["linux"]},
        ],
    }
    after = pc.batch_wait_for_runner(batch, first)
    second = {"run_id": "1777", "jobs": [{"name": "ci/linux", "labels": ["linux"]}]}

    pc.batch_wait_for_runner(after, second)

    assert len(comments) == 1


if __name__ == "__main__":
    raise SystemExit(__import__("pytest").main([__file__, "-q"]))
