"""A PR-wide agent-run cap and foreign-platform CI failures must stop before more agent work."""
import fixture_config  # noqa: E402,I001

import os
import subprocess
import sys
from pathlib import Path


def run_probe(tmp_path, assertions):
    root = Path(__file__).resolve().parents[2]
    source = root / "bin" / "pr-chain"
    code = f"""
import importlib.machinery
import importlib.util
import json
import pathlib
import sys
import types

source = pathlib.Path({str(source)!r})
loader = importlib.machinery.SourceFileLoader("prchain_issue133_probe", str(source))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
import chain_engine, chain_steps
{assertions}
"""
    env = os.environ.copy()
    env["PR_CHAIN_CONFIG"] = fixture_config.path()
    env["KIT_WORK"] = str(tmp_path / "work")
    env["PR_CHAIN_WT_ROOT"] = str(tmp_path / "worktrees")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_total_agent_run_cap_stops_before_another_agent(tmp_path):
    out = run_probe(
        tmp_path,
        """
module.LIM["max_agent_runs_per_pr"] = 2
module.agent_run_count = lambda _pr: 2
module.repeated_findings = lambda _pr: ["same P1 finding on two runs"]
module.die = lambda pr, status, why: (pr, status, why)
flow = {
    "start": "agent",
    "limits": {"max_agent_runs_per_pr": {"value": 2}},
    "nodes": {"agent": {"do": "noop", "kind": "agent", "next": {"ok": "DONE"}}},
    "end_states": {"DONE": {"no_die": True}, "NEEDS-PERSON": {}},
}
result = chain_engine.run(vars(module), 133, types.SimpleNamespace(), flow=flow)
assert result == "NEEDS-PERSON", result
""",
    )
    reason = next((line for line in out.splitlines() if "NEEDS-PERSON:" in line), "")
    assert "2" in reason and "same P1 finding on two runs" in reason, out


def test_foreign_platform_ci_failure_holds_before_fixer(tmp_path):
    run_probe(
        tmp_path,
        """
head = "a" * 40
called = []
pc = types.SimpleNamespace(
    DRY=False,
    CHECKS=("ci/tests",),
    DRIFT_TRIES=3,
    FoldResource=type("FoldResource", (Exception,), {}),
    FoldRed=type("FoldRed", (Exception,), {}),
    ci_red=lambda _pr, _head: [{"name": "ci/tests", "conclusion": "FAILURE"}],
    foreign_platform_ci_failures=lambda _bad: ["macOS tests (macOS)"] ,
    foreign_ci_hold=lambda *_args: True,
    fold_or_red=lambda _pr, **_kwargs: head,
    fetch=lambda _info: "b" * 40,
    contains_main=lambda *_args: True,
    base_remote_ref=lambda: "origin/main",
    pr_info=lambda _pr, **_kwargs: {},
    branch_head=lambda _info: head,
    main_flake_rerun=lambda *_args: False,
    ci_findings=lambda *_args: called.append("fixer"),
    ledger=lambda **_kwargs: None,
    log=lambda *_args: None,
    set_state=lambda *_args, **_kwargs: None,
    WORK=pathlib.Path("/tmp"),
)
ctx = types.SimpleNamespace(pc=pc, pr=133, head=head, counts={"rounds": 1}, verdict=None, vp=None, src="", why="")
outcome = chain_steps.ci_red(ctx, {})
assert outcome == "platform_hold", (outcome, ctx.why)
assert "macOS tests" in ctx.why and "macOS" in ctx.why, ctx.why
assert called == [], called
flow = module.FLOW
assert flow["nodes"]["ci_red"]["next"]["platform_hold"] == "NEEDS-PERSON"
pc.ci_red = lambda _pr, _head: [{"name": "optional-check", "conclusion": "FAILURE"}]
outcome = chain_steps.ci_red(ctx, {})
assert outcome == "not_red", (outcome, ctx.why)
assert called == [], called
""",
    )


def test_required_foreign_failure_holds_even_with_optional_host_failure(tmp_path):
    run_probe(
        tmp_path,
        """
module.sys.platform = "linux"
module.gh_json = lambda *_args: {"jobs": [
    {"databaseId": 34, "name": "required tests (macOS)", "labels": ["macos-15"], "conclusion": "failure"},
    {"databaseId": 35, "name": "optional lint (ubuntu)", "labels": ["ubuntu-24.04"], "conclusion": "failure"},
]}
bad = [
    {"name": "ci/tests", "detailsUrl": "https://github.com/example-org/example-repo/actions/runs/12/job/34"},
    {"name": "optional-check", "detailsUrl": "https://github.com/example-org/example-repo/actions/runs/12/job/35"},
]
called = []
pc = types.SimpleNamespace(
    CHECKS=("ci/tests",), DRY=True, ci_red=lambda *_args: bad,
    foreign_platform_ci_failures=module.foreign_platform_ci_failures,
    foreign_ci_hold=lambda *_args: True,
    branch_head=lambda _info: "a" * 40, pr_info=lambda _pr, **_kwargs: {},
    main_flake_rerun=lambda *_args: False,
    ci_findings=lambda *_args: called.append("fixer"),
    ledger=lambda **_kwargs: None, log=lambda *_args: None,
    release=lambda *_args: None,
)
ctx = types.SimpleNamespace(pc=pc, pr=133, head="a" * 40, counts={"rounds": 1},
                            verdict=None, vp=None, src="", why="")
assert chain_steps.ci_red(ctx, {}) == "platform_hold"
assert "required tests (macOS)" in ctx.why and "macOS" in ctx.why, ctx.why
assert called == [], called
""",
    )


def test_agent_run_count_and_foreign_platform_detection_use_ledger_and_job_os(tmp_path):
    run_probe(
        tmp_path,
        f"""
module.LEDGER = pathlib.Path({str(tmp_path / 'ledger.jsonl')!r})
module.LEDGER.write_text("\\n".join([
    json.dumps({{"stage": "agent", "pr": 133, "head": "old"}}),
    json.dumps({{"stage": "agent", "pr": 8, "head": "other"}}),
    json.dumps({{"stage": "agent", "pr": 133, "head": "new"}}),
]) + "\\n")
assert module.agent_run_count(133) == 2
verdict_dir = module.WORK / "prs" / "133"
(verdict_dir / "r1").mkdir(parents=True)
(verdict_dir / "r2").mkdir()
(verdict_dir / "r1" / "verdict.md").write_text("FAIL\\nFindings:\\n- P1 src/a.py:4 - same finding - details\\n")
(verdict_dir / "r2" / "verdict.md").write_text("FAIL\\nFindings:\\n- P1 src/a.py:9 - same finding - details\\n")
assert "seen 2 times" in module.repeated_findings(133)[0]

module.sys.platform = "linux"
module.gh_json = lambda *_args: {{"jobs": [{{
    "databaseId": 34,
    "name": "tests (macOS, 3.13)",
    "labels": ["macos-15"],
    "conclusion": "failure",
}}]}}
bad = [{{"name": "ci/tests", "detailsUrl": "https://github.com/example-org/example-repo/actions/runs/12/job/34"}}]
assert module.foreign_platform_ci_failures(bad) == ["tests (macOS, 3.13) (macOS)"]
module.gh_json = lambda *_args: {{"jobs": [{{
    "databaseId": 34,
    "name": "tests (ubuntu, 3.13)",
    "labels": ["ubuntu-24.04"],
    "conclusion": "failure",
}}]}}
assert module.foreign_platform_ci_failures(bad) == []
""",
    )


def test_foreign_platform_detection_matches_rest_job_id(tmp_path):
    run_probe(
        tmp_path,
        """
module.sys.platform = "linux"
module.gh_json = lambda *_args: {"jobs": [{
    "id": 34,
    "name": "required tests",
    "labels": ["macos-15"],
    "conclusion": "failure",
}]}
bad = [{"name": "ci/tests", "detailsUrl": "https://github.com/example-org/example-repo/actions/runs/12/job/34"}]
assert module.foreign_platform_ci_failures(bad) == ["required tests (macOS)"]
""",
    )


def test_run_level_url_with_host_failure_does_not_hold(tmp_path):
    run_probe(
        tmp_path,
        """
module.sys.platform = "linux"
module.gh_json = lambda *_args: {"jobs": [
    {"id": 34, "name": "required tests", "labels": ["macos-15"], "conclusion": "failure"},
    {"id": 35, "name": "optional lint", "labels": ["ubuntu-24.04"], "conclusion": "failure"},
]}
bad = [{"name": "ci/tests", "detailsUrl": "https://github.com/example-org/example-repo/actions/runs/12"}]
assert module.foreign_platform_ci_failures(bad) == []
""",
    )


if __name__ == "__main__":  # CI runs these files directly, not through pytest.
    import tempfile
    for test in (test_total_agent_run_cap_stops_before_another_agent,
                 test_foreign_platform_ci_failure_holds_before_fixer,
                 test_required_foreign_failure_holds_even_with_optional_host_failure,
                 test_agent_run_count_and_foreign_platform_detection_use_ledger_and_job_os,
                 test_foreign_platform_detection_matches_rest_job_id,
                 test_run_level_url_with_host_failure_does_not_hold):
        with tempfile.TemporaryDirectory(prefix="issue133-") as tmp:
            test(Path(tmp))
    print("issue 133 agent run cap: PASS")
