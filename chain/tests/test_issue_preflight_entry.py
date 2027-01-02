"""Exercise the actual CLI preflight adapter with a simulated GitHub and agent."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("preflight_entry", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
# build_issue builds only for a verified issue owner; the owner names the branch the build works on
OWNER = SimpleNamespace(kind="issue", number=34, supervisor=None, snapshot=SimpleNamespace(
    record=SimpleNamespace(owned_branch_ref="refs/heads/fix/issue-34-example")))


def test_cli_review_closes_with_evidence_and_waits_for_open_pr():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        actions = []
        issue = {"number": 34, "state": "OPEN", "updatedAt": "2026-01-01T00:00:00Z", "id": "I_34"}
        links = [{"number": 34, "id": "I_34"}]
        decision = {
            "outcome": "CLOSE_DUPLICATE", "explanation": "Same request.",
            "evidence": [{"reference": "#12", "finding": "The same behavior is requested."}],
            "unverified": [], "related_issue": 12, "related_pr": None, "comment": "Covered by #12.",
        }

        def github(*args):
            if args[:2] == ("issue", "view"):
                row = issue if args[2] == "34" else {"number": 12, "state": "OPEN"}
                return {k: row[k] for k in args[-1].split(",") if k in row}
            if args[0] == "api" and "/issues?" in args[1]:
                return [[issue]]
            if args[0] == "api" and "/pulls?" in args[1]:
                return [[]]
            if args[:2] == ("pr", "view"):
                row = {"number": 25, "state": "OPEN", "closingIssuesReferences": links}
                return {k: row[k] for k in args[-1].split(",") if k in row}
            raise AssertionError(args)

        def command(*args, **kwargs):
            if args[0] == "git":
                return subprocess.CompletedProcess(args, 0, "abc123 refs/heads/main\n", "")
            actions.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        def agent(_role, _model, brief, _cwd, outdir, _issue):
            assert "issues.json" in brief.read_text()
            (outdir / "decision.json").write_text(json.dumps(decision))
            return {"rc": 0}

        with patch.multiple(
            pc, gh_json=github, sh=command, run_agent=agent, CHECKOUT=root, WORK=root, WT_ROOT=root / "wt",
            make_wt=lambda path, *_args, **_kwargs: path.mkdir(parents=True),
            drop_wt=lambda path, *_args, **_kwargs: shutil.rmtree(path, ignore_errors=True),
            STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD",
        ), patch.object(pc.config, "prompt_file", return_value=ROOT / "chain/prompts/issue-preflight.md"):
            assert pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), root, "abc123") == "closed"
            assert [action[2] for action in actions] == ["comment", "close"]
            assert "The same behavior is requested." in actions[0][-1]
            actions.clear()
            decision.update(outcome="COVERED_BY_OPEN_PR", related_issue=None, related_pr=25, comment="")
            assert pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), root, "abc123") == {"wait_pr": 25}
            assert not actions
            links.clear()
            assert pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), root, "abc123") == "retry"
            assert not actions
            decision.update(outcome="CLOSE_FIXED", related_pr=None, comment="Fixed.")
            with patch.object(pc, "sh", return_value=subprocess.CompletedProcess([], 0, "newhead refs/heads/main\n", "")):
                try:
                    pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), root, "abc123")
                except ValueError as exc:
                    assert "base branch changed" in str(exc)
                else:
                    raise AssertionError("the review must not close an issue after main changes")
            assert not actions


def test_review_runs_in_the_stage_worktree_the_sandbox_checks():
    """#422: the read-only sandbox checks wt_for(outdir); the review must run there, on main, and drop it after."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        issue_dir = root / "issues" / "34"
        issue_dir.mkdir(parents=True)
        issue = {"number": 34, "state": "OPEN", "updatedAt": "2026-01-01T00:00:00Z"}
        made, dropped, seen = [], [], {}
        decision = {"outcome": "BUILD", "explanation": "Still open.",
                    "evidence": [{"reference": "chain/x.py", "finding": "The bug is present."}],
                    "unverified": [], "related_issue": None, "related_pr": None, "comment": ""}

        def github(*args):
            if args[:2] == ("issue", "view"):
                return issue
            if args[0] == "api":
                return [[issue]] if "/issues?" in args[1] else [[]]
            raise AssertionError(args)

        def agent(_role, _model, brief, cwd, outdir, _issue):
            seen.update(cwd=cwd, expected=pc.wt_for(outdir), exists=cwd.is_dir(), brief=brief.read_text())
            (outdir / "decision.json").write_text(json.dumps(decision))
            return {"rc": 0}

        def make_worktree(path, ref, *_args, **_kwargs):
            made.append(ref)
            path.mkdir(parents=True)

        def drop_worktree(path, *_args, **_kwargs):
            dropped.append(path)
            shutil.rmtree(path, ignore_errors=True)

        with patch.multiple(
            pc, WORK=root, WT_ROOT=root / "wt", CHECKOUT=root, gh_json=github, run_agent=agent,
            sh=lambda *args, **_kwargs: subprocess.CompletedProcess(args, 0, "abc123 refs/heads/main\n", ""),
            make_wt=make_worktree, drop_wt=drop_worktree, STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD",
        ), patch.object(pc.config, "prompt_file", return_value=ROOT / "chain/prompts/issue-preflight.md"):
            assert pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), issue_dir, "abc123") == "build"
        assert seen["cwd"] == seen["expected"] and seen["exists"]
        assert f"Repository checkout: {seen['cwd']}" in seen["brief"]
        assert made == ["abc123"] and dropped == [seen["cwd"]] and not seen["cwd"].exists()


def test_local_issue_wait_ends_when_related_pr_closes():
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        path = work / "issues" / "34" / "STATE.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"status": "WAITING-PR", "related_pr": 25}))
        with patch.multiple(
            pc, WORK=work, CLAIMS=work / "claims",
            migrate_build_failure=lambda _number, state, _history: state,
            pr_info=lambda *_args, **_kwargs: {"state": "OPEN"},
        ):
            assert pc.local_issue_work(34, {}) == "waiting for PR #25"
            with patch.object(pc, "pr_info", return_value={"state": "CLOSED"}):
                assert pc.local_issue_work(34, {}) is None
            with patch.object(pc, "pr_info", side_effect=RuntimeError("unavailable")):
                assert pc.local_issue_work(34, {}) == "related PR state is unavailable"


def test_build_stops_before_builder_when_preflight_closes_issue():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        worktree = root / "worktree"
        output = root / "issue"
        output.mkdir()
        calls = []

        def command(*args, **_kwargs):
            output_text = "base\n" if "rev-parse" in args else ""
            return subprocess.CompletedProcess(args, 0, output_text, "")

        def github(*args):
            if args[:2] == ("pr", "list"):
                return []
            return {"number": 34, "title": "Example", "body": "", "state": "OPEN"}

        def make_worktree(path, *_args, **_kwargs):
            path.mkdir()

        with patch.multiple(
            pc, STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD", WORK=root,
            CHECKOUT=root, DRY=False, gh_json=github, sh=command, current_shared_owner=lambda: OWNER,
            issue_dir=lambda _number: output, wt_for=lambda _directory: worktree,
            make_wt=make_worktree, drop_wt=lambda _path: calls.append("cleanup"),
            preflight_issue=lambda *_args, **_kwargs: "closed",
            issue_end=lambda _number, status, _why: calls.append(status) or status,
            run_agent=lambda *_args, **_kwargs: calls.append("builder"),
            is_our_author=lambda _author: True,
        ), patch.object(pc.CFG, "budgets", {"enabled": False}):
            assert pc.build_issue(34, SimpleNamespace(build_model="fixture")) == "CLOSED"
            assert calls == ["cleanup", "CLOSED"]

            calls.clear()
            worktree.rmdir()
            with patch.object(pc, "preflight_issue", side_effect=RuntimeError("review unavailable")), patch.object(
                pc, "issue_end", side_effect=lambda _number, status, _why, **kwargs: calls.append((status, kwargs)) or status
            ):
                assert pc.build_issue(34, SimpleNamespace(build_model="fixture")) == "BUILD-ERROR"
            assert calls[0] == "cleanup"
            assert calls[1][0] == "BUILD-ERROR"
            assert calls[1][1]["retry_at"] > 0


def test_retry_initializes_budget_after_old_worktree_is_archived():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        issue = root / "issues" / "34"
        issue.mkdir(parents=True)
        worktree = issue / "checkout"
        worktree.mkdir()
        (issue / "STATE.json").write_text('{}')
        ledger_events = []

        def issue_dir(_number):
            issue.mkdir(parents=True, exist_ok=True)
            return issue

        def save_budget(_number, **values):
            (issue / "STATE.json").write_text(json.dumps(values))

        def preflight(*_args, **_kwargs):
            assert json.loads((issue / "STATE.json").read_text())["budget"]["usd"] == 10
            return "closed"

        def command(*args, **_kwargs):
            return subprocess.CompletedProcess(args, 0, "base\n" if "rev-parse" in args else "", "")

        with patch.multiple(
            pc, STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD", WORK=root,
            CHECKOUT=root, LEDGER=root / "ledger", DRY=False,
            gh_json=lambda *args: [] if args[:2] == ("pr", "list") else
                {"number": 34, "title": "Example", "body": "", "state": "OPEN"},
            sh=command, current_shared_owner=lambda: OWNER, issue_dir=issue_dir,
            wt_for=lambda _directory: worktree, drop_wt=lambda path: shutil.rmtree(path),
            make_wt=lambda path, *_args, **_kwargs: path.mkdir(), issue_set=save_budget,
            preflight_issue=preflight, ledger=lambda **kwargs: ledger_events.append(kwargs),
            issue_end=lambda _number, status, _why: status,
        ), patch.object(
            pc.CFG, "budgets", {"enabled": True}
        ), patch.object(pc.budgets, "estimate", return_value={"size": "small", "basis": "test"}), patch.object(
            pc.budgets, "resolve", return_value={"usd": 10}
        ):
            assert pc.build_issue(34, SimpleNamespace(build_model="fixture")) == "CLOSED"
            assert any(event.get("stage") == "budget-plan" for event in ledger_events)
