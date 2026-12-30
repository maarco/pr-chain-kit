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


if __name__ == "__main__":
    raise SystemExit(__import__("pytest").main([__file__, "-q"]))
