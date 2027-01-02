"""#927: busy screenshot runs release their PR slot without becoming a UI failure."""

import fixture_config  # noqa: I001

import importlib.machinery
import importlib.util
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[2]
HEAD = "a" * 40


def load_chain(tmp_path, config_path=None):
    os.environ["PR_CHAIN_CONFIG"] = config_path or fixture_config.path()
    os.environ["KIT_WORK"] = str(tmp_path / "work")
    os.environ["PR_CHAIN_WT_ROOT"] = str(tmp_path / "wt")
    source = ROOT / "bin" / "pr-chain"
    name = f"issue927_{tmp_path.name}"
    loader = importlib.machinery.SourceFileLoader(name, str(source))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    module.WORK = tmp_path / "work"
    module.WORK.mkdir(parents=True, exist_ok=True)
    return module


def configure_review(chain, tmp_path, verdict, attempts=()):
    chain.DRY = False
    chain.UI_STACK = Path("stack-script")
    chain.CFG.ui_load_per_core_limit = 3.0
    chain.pr_info = lambda _pr: {
        "title": "UI change", "body": "", "author": {"login": "owner"},
        "files": [{"path": "web/App.tsx"}], "closingIssuesReferences": [],
    }
    chain.fetch = lambda _info: "main"
    chain.make_wt = lambda path, _head: Path(path).mkdir(parents=True, exist_ok=True)
    chain.drop_wt = lambda _path: None
    chain.read_only_worktree_changed = lambda *_args: False
    chain.term_shots = lambda *_args: "none"
    chain.render = lambda *_args, **_kwargs: "brief"
    chain.pr_body_guidance = lambda *_args: ""
    chain.ui_focus = lambda *_args: "focus"
    chain.write_open_issues = lambda *_args: None
    chain.ledger = lambda **_kwargs: None
    chain.log = lambda _message: None
    chain.write_readonly_proof = lambda *_args: None
    stack_calls = []
    chain.sh = lambda *args, **_kwargs: stack_calls.append(args) or types.SimpleNamespace(
        returncode=0, stdout="http://127.0.0.1:1\n", stderr=""
    )
    reviewer_calls = []

    def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
        reviewer_calls.append(outdir)
        review_dir = Path(outdir)
        shots = review_dir / "shots"
        shots.mkdir(exist_ok=True)
        (review_dir / "ui-verdict.md").write_text(verdict, encoding="utf-8")
        for index, attempt in enumerate(attempts):
            (shots / f"screenshot-attempt-{index}.json").write_text(json.dumps(attempt), encoding="utf-8")
        return {}

    chain.run_agent = run_agent
    return reviewer_calls, stack_calls


def test_busy_load_before_ui_review_skips_the_stack_and_records_reason(tmp_path):
    chain = load_chain(tmp_path)
    reviewer_calls, stack_calls = configure_review(
        chain, tmp_path, "FAIL\nSummary: the shot could not be produced because page.goto timed out\n"
    )
    chain.one_minute_load_per_core = lambda: 4.25

    verdict, path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "COMPUTER-BUSY", f"busy host started the UI review and returned {verdict}"
    assert not reviewer_calls, "the UI reviewer started while the host was over its load limit"
    assert not any(args[2] == "up" for args in stack_calls), "the scratch app stack started while the host was busy"
    reason = path.read_text(encoding="utf-8")
    assert reason.startswith("NO-VERDICT\n") and "computer busy" in reason.lower(), reason
    assert "4.25" in reason and "3" in reason, reason


def test_load_at_limit_allows_ui_review_to_start(tmp_path):
    chain = load_chain(tmp_path)
    reviewer_calls, stack_calls = configure_review(chain, tmp_path, "FAIL\nSummary: the reviewer ran\n")
    chain.one_minute_load_per_core = lambda: 3.0

    verdict, _path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "FAIL", verdict
    assert len(reviewer_calls) == 1, "load at the configured limit must start the screenshot check"
    assert any(args[2] == "up" for args in stack_calls), "the UI stack did not start at the configured limit"


def test_only_hot_timeout_attempts_turn_screenshot_only_fail_into_busy_no_verdict(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [
        {"status": "timeout", "operation": "goto", "load_per_core": 4.25, "screenshots_completed": 0},
        {"status": "timeout", "operation": "screenshot", "load_per_core": 4.5, "screenshots_completed": 0},
    ]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: the shot could not be produced because page.goto timed out\n",
        attempts,
    )
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "COMPUTER-BUSY", f"screenshot-only timeout was treated as {verdict}"
    assert path.read_text(encoding="utf-8").startswith("NO-VERDICT\n")
    assert "computer busy" in path.read_text(encoding="utf-8").lower()


def test_playwright_timeout_summary_turns_timeout_only_fail_into_busy_no_verdict(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{"status": "timeout", "operation": "goto", "load_per_core": 4.25, "screenshots_completed": 0}]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: Page.goto: Timeout 30000ms exceeded; the page never loaded.\n",
        attempts,
    )
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "COMPUTER-BUSY", f"timeout-only fail stayed {verdict}"
    assert path.read_text(encoding="utf-8").startswith("NO-VERDICT\n")


def test_structured_shot_unavailable_finding_turns_timeout_only_fail_into_busy(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{"status": "timeout", "operation": "goto", "load_per_core": 4.25, "screenshots_completed": 0}]
    configure_review(
        chain,
        tmp_path,
        f"FAIL\nhead {HEAD}\nFindings:\n"
        "- P2 none: THE shot - cannot be produced (Page.goto: Timeout 30000ms exceeded) - add a browser proof scenario.\n"
        "Summary: The shot could not be produced because Page.goto timed out.\n",
        attempts,
    )
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "COMPUTER-BUSY", f"structured timeout-only fail stayed {verdict}"
    assert path.read_text(encoding="utf-8").startswith("NO-VERDICT\n")


def test_contextual_playwright_timeout_summary_turns_timeout_only_fail_into_busy(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{"status": "timeout", "operation": "goto", "load_per_core": 4.25, "screenshots_completed": 0}]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: Browser automation failed: Page.goto: Timeout 30000ms exceeded.\n",
        attempts,
    )
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, _path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "COMPUTER-BUSY", f"contextual timeout-only fail stayed {verdict}"


def test_real_ui_finding_stays_fail_when_timeout_evidence_is_present(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{"status": "timeout", "operation": "goto", "load_per_core": 4.25}]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: the Save button is missing from the rendered form.\n",
        attempts,
    )
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, _path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "FAIL", f"a real UI finding was hidden by busy-host timeout evidence: {verdict}"


def test_a_timeout_under_the_load_limit_does_not_hide_a_screenshot_only_fail(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{"status": "timeout", "operation": "goto", "load_per_core": 2.5}]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: the shot could not be produced because page.goto timed out\n",
        attempts,
    )
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, _path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "FAIL", f"a timeout below the configured load limit was downgraded: {verdict}"


def test_completed_blank_capture_plus_hot_timeout_is_not_timeout_only(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{
        "status": "timeout", "operation": "reload", "load_per_core": 4.25, "screenshots_completed": 1,
    }]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: the shot could not be produced because page.goto timed out\n",
        attempts,
    )
    original = chain.run_agent

    def run_agent(*args, **kwargs):
        result = original(*args, **kwargs)
        outdir = args[4] if len(args) > 4 else kwargs["outdir"]
        shots = Path(outdir) / "shots"
        (shots / "blank-route-desktop-dark.png").write_bytes(b"blank image")
        return result

    chain.run_agent = run_agent
    chain.screenshot_problems = lambda _shots: {"blank-route-desktop-dark.png": "blank screenshot"}
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, _path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "NO-VERDICT", f"a completed blank capture plus a later timeout was downgraded to {verdict}"


def test_legacy_timeout_record_without_capture_count_keeps_blank_capture_no_verdict(tmp_path):
    chain = load_chain(tmp_path)
    attempts = [{"status": "timeout", "operation": "reload", "load_per_core": 4.25}]
    configure_review(
        chain,
        tmp_path,
        "FAIL\nSummary: the shot could not be produced because page.goto timed out\n",
        attempts,
    )
    original = chain.run_agent

    def run_agent(*args, **kwargs):
        result = original(*args, **kwargs)
        outdir = args[4] if len(args) > 4 else kwargs["outdir"]
        shots = Path(outdir) / "shots"
        (shots / "blank-route-desktop-dark.png").write_bytes(b"blank image")
        return result

    chain.run_agent = run_agent
    chain.screenshot_problems = lambda _shots: {"blank-route-desktop-dark.png": "blank screenshot"}
    chain.one_minute_load_per_core = lambda: 1.0

    verdict, path, _head = chain.ui_review(7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True))

    assert verdict == "NO-VERDICT", f"a blank capture with a legacy timeout record was downgraded to {verdict}"
    assert "unacceptable screenshots" in path.read_text(encoding="utf-8").lower()


def test_busy_ui_no_verdict_does_not_consume_the_retry_count(tmp_path):
    chain = load_chain(tmp_path)
    state_path = chain.state_path(7)
    state_path.write_text(json.dumps({"head": HEAD, "retries": {HEAD: 2}}), encoding="utf-8")
    chain.chain_label = lambda *_args, **_kwargs: None
    chain.ledger = lambda **_kwargs: None
    chain.release = lambda *_args: None
    chain.log = lambda _message: None
    chain.die(7, "UI-NO-VERDICT", "computer busy: load per core 4.25 exceeds limit 3")

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["retries"][HEAD] == 2, f"a busy screenshot wait consumed a machine retry: {state}"


def load_board(tmp_path):
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_WORK"] = str(tmp_path / "board-work")
    source = ROOT / "bin" / "pr-chain-board"
    name = f"issue927_board_{tmp_path.name}"
    loader = importlib.machinery.SourceFileLoader(name, str(source))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def test_board_counts_only_prs_waiting_for_a_busy_computer(tmp_path):
    board = load_board(tmp_path)
    board.WORK = tmp_path / "board-work"
    prs = board.WORK / "prs"
    prs.mkdir(parents=True)
    (prs / "7").mkdir()
    (prs / "7" / "STATE.json").write_text(
        json.dumps({"status": "UI-NO-VERDICT", "why": "computer busy: load per core 4.25 exceeds limit 3"}),
        encoding="utf-8",
    )
    (prs / "8").mkdir()
    (prs / "8" / "STATE.json").write_text(
        json.dumps({"status": "UI-NO-VERDICT", "why": "the UI reviewer wrote no verdict"}), encoding="utf-8"
    )

    assert board.ui_busy_wait_count() == 1, "the board did not count the PR waiting on host load"
    assert "computer_busy_waits" in board.PAGE, "the board page does not display the busy-wait count"


def test_ui_load_per_core_limit_has_a_safe_default_and_accepts_a_setting(tmp_path):
    chain = load_chain(tmp_path)
    assert chain.CFG.ui_load_per_core_limit == 3.0

    config = chain.config.Cfg()
    config.load({"ui": {"load_per_core_limit": 4.5}}, env={}, near=tmp_path, fallback=tmp_path)
    assert config.ui_load_per_core_limit == 4.5


def test_reentering_same_ui_review_directory_three_times(tmp_path):
    chain = load_chain(tmp_path)
    configure_review(chain, tmp_path, f"PASS\nhead {HEAD}\nSummary: all good\n")
    chain.one_minute_load_per_core = lambda: 0.0

    with patch.object(chain.time, "time", return_value=1700000000):
        for _ in range(3):
            verdict, _path, _head = chain.ui_review(
                7, 1, HEAD, types.SimpleNamespace(ui_model="vision", no_post=True)
            )
            assert verdict == "PASS", verdict


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
