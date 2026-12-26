"""A STOPPED run persists the operator hold in its PR state (#647)."""
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
shared_steps = importlib.import_module("shared_steps")

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("operator_stopped_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


def main():
    with tempfile.TemporaryDirectory(prefix="pr-chain-operator-stopped-") as raw_tmp:
        pc.WORK = Path(raw_tmp) / "work"
        pc.DRY = False
        pc.log = pc.ledger = pc.release = pc.cleanup_pr = lambda *args, **kwargs: None
        pc.chain_label = lambda *args, **kwargs: None
        pc.now = lambda: "2026-12-22T00:00:00Z"

        pc.die(647, "STOPPED", "STOP file")
        state_path = pc.state_path(647)
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state.get("status") == "STOPPED", state
        assert state.get("operator_stopped") is True, f"STOPPED state did not persist its operator hold: {state}"

        pc.die(647, "STOPPED", "STOP file")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state.get("operator_stopped") is True, f"repeated STOPPED finalization cleared its operator hold: {state}"

        pc.set_state(648, status="running", operator_stopped=False)
        pc.set_state(648, status="STOPPED", why="doctor: the chain process is gone (killed or stopped); free for the next run")
        recovery_state = json.loads(pc.state_path(648).read_text(encoding="utf-8"))
        ctx = SimpleNamespace(pc=SimpleNamespace(
            CFG=SimpleNamespace(branch="main"), is_our_author=lambda _author: True,
            exclusion=lambda *_args: None, batch_pr_reason=lambda *_args: None, state_path=pc.state_path,
        ), external_entry="auto", external_context={})
        pr = {"number": 648, "author": {"login": "worker"}, "baseRefName": "main", "isCrossRepository": False}
        assert shared_steps._pr_is_candidate(ctx, pr), f"doctor recovery failed to free STOPPED PR: {recovery_state}"

        stale_doctor_pr = {
            "number": 650, "author": {"login": "owner"}, "baseRefName": "main",
            "headRefName": "doctor", "headRefOid": "ghi", "state": "OPEN",
            "isCrossRepository": False,
        }
        pc.state_path(650).write_text(json.dumps({
            "status": "STOPPED",
            "why": "doctor: the chain process is gone; free for the next run",
            "operator_stopped": True,
            "head": "ghi",
        }), encoding="utf-8")
        stale_doctor_observed = (
            pc.owner_reason(stale_doctor_pr, ""),
            shared_steps._pr_is_candidate(ctx, stale_doctor_pr),
        )
        assert stale_doctor_observed == (None, True), (
            f"doctor STOPPED with a legacy operator flag stayed parked: {stale_doctor_observed!r}"
        )

        legacy_state = pc.state_path(649)
        legacy_state.write_text(json.dumps({
            "status": "STOPPED", "why": "STOP file", "head": "abc", "operator_stopped": False,
        }), encoding="utf-8")
        legacy_pr = {
            "number": 649, "author": {"login": "owner"}, "baseRefName": "main",
            "headRefName": "operator-stop", "headRefOid": "abc", "state": "OPEN",
            "isCrossRepository": False,
        }
        assert pc.owner_reason(legacy_pr, "") == "stopped by operator; run the chain manually to resume", \
            "legacy operator STOP state was ranked as free"
        assert not shared_steps._pr_is_candidate(ctx, legacy_pr), "legacy operator STOP state was automatically selectable"

        flag_only_pr = {
            "number": 651, "author": {"login": "owner"}, "baseRefName": "main",
            "headRefName": "operator-stop", "headRefOid": "def", "state": "OPEN",
            "isCrossRepository": False,
        }
        pc.state_path(651).write_text(json.dumps({
            "status": "STOPPED", "operator_stopped": True, "head": "def",
        }), encoding="utf-8")
        flag_only_observed = (
            pc.owner_reason(flag_only_pr, ""),
            shared_steps._pr_is_candidate(ctx, flag_only_pr),
        )
        assert flag_only_observed == (
            "stopped by operator; run the chain manually to resume", False,
        ), f"operator STOP state without a reason became selectable: {flag_only_observed!r}"

        unknown_reason_pr = {
            "number": 652, "author": {"login": "owner"}, "baseRefName": "main",
            "headRefName": "operator-stop", "headRefOid": "ghi", "state": "OPEN",
            "isCrossRepository": False,
        }
        pc.state_path(652).write_text(json.dumps({
            "status": "STOPPED",
            "operator_stopped": True,
            "why": "operator requested that this PR remain parked",
            "head": "ghi",
        }), encoding="utf-8")
        unknown_reason_observed = (
            pc.owner_reason(unknown_reason_pr, ""),
            shared_steps._pr_is_candidate(ctx, unknown_reason_pr),
        )
        assert unknown_reason_observed == (
            "stopped by operator; run the chain manually to resume", False,
        ), f"operator STOP state with a nonempty reason became selectable: {unknown_reason_observed!r}"
    print("PASS: STOPPED persists operator_stopped=true")


if __name__ == "__main__":
    main()
