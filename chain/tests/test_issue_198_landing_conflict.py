"""Conflicts discovered during landing go to the fixer."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
with tempfile.TemporaryDirectory() as temp:
    os.environ["KIT_WORK"] = temp + "/work"
    os.environ["PR_CHAIN_WT_ROOT"] = temp + "/wt"
    loader = importlib.machinery.SourceFileLoader("issue198", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    __import__("gh_legacy").offline()  # no test reaches the real gh (#353)
    fixture_config.start_at_pr_steps()
    pc.WORK.joinpath("prs/1").mkdir(parents=True)
    args = SimpleNamespace(max_rounds=4, max_audits=2, max_ui=3, vision_ok=False, no_gate=False,
                           no_post=True, no_human=True, land=True, review_model="review", gate_model="gate", addendum_model="gate", escalate_model="gate",
                           ui_model="ui", fix_model="fix")
    info = {"state": "OPEN", "author": {"login": next(iter(pc.OUR_AUTHORS))}, "files": [], "headRefOid": "old"}
    def scenario(mode, outcome="merged", approval_ok=True):
        head = ["old"]
        calls = []

        def fixer(pr, rnd, model, verdict, old, last):
            calls.append((verdict.read_text(), old))
            if outcome:
                head[0] = outcome
            return outcome, "pushed" if outcome else "unresolved"

        def approval(pr, current_info, state, current):
            calls.append(("approval", current))
            return state if approval_ok else None

        with patch.multiple(pc, DRY=False, claim=lambda pr: True, release=lambda pr: None,
                            chain_label=lambda *a: None, pr_info=lambda pr: info,
                            branch_head=lambda info: head[0], fold=lambda *a: None if head[0] == "old" else head[0],
                            fix=fixer, standing_approval=approval, log=lambda *a: None,
                            ledger=lambda **kw: None, cover_moved_head=lambda *a: ("PASS", None, head[0], "addendum"),
                            audit_current=lambda *a: ("PASS", None, head[0]),
                            ci_pending=lambda *a: False, wait_ci=lambda *a: "GREEN", land=lambda *a: "MERGED",
                            main_only_move=lambda old, new: new == "merged"):
            result = pc.run_chain(1, args, **({"approved": {"gate_head": "old"}} if mode == "approved"
                                             else {"from_gate": True}))
        assert calls and "`git merge origin/main`" in calls[0][0], (result, calls)
        assert "keep both sides' intent" in calls[0][0]
        return result, calls

    result, calls = scenario("approved")
    assert ("approval", "merged") in calls, calls
    assert result == "MERGED", result
    assert json.loads(pc.state_path(1).read_text())["status"] != "RESTING"
    assert scenario("audited")[0] == "MERGED"
    assert scenario("approved", outcome=None)[0] == "RESTING"
    assert scenario("approved", approval_ok=False)[0] == "RESTING"
    assert scenario("approved", outcome="code")[0] == "RESTING"
print("landing conflict checks passed")
