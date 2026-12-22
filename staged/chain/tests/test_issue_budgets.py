"""Per-issue spend budgets: estimation, overrides, stage stops, and unknown actuals."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import budgets

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="issue-budget-test-")).resolve()
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(SCRATCH / "work"))
sys.path.insert(0, str(ROOT / "agent-kit"))
loader = importlib.machinery.SourceFileLoader("prchain_budget", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_budget", loader))
loader.exec_module(pc)


def check_plan_estimate_uses_acceptance_items_files_and_effort_tags():
    estimate = budgets.estimate(
        "## Acceptance criteria\n- One\n- Two\n- Three\nFiles: src/a.py, tests/test_a.py\nEffort: ui, tests:deep",
        settings=budgets.DEFAULTS,
    )
    assert estimate["size"] == "extra_large"
    assert estimate["kind"] == "estimate"
    assert estimate["basis"] == {"acceptance_items": 3, "files": 2, "tags": ["tests:deep", "ui"]}


def check_person_size_override_wins_and_is_optional():
    assert budgets.resolve("small", "large", budgets.DEFAULTS)["size"] == "large"
    assert budgets.resolve(None, None, budgets.DEFAULTS) is None


def check_over_budget_stops_with_spend_budget_and_remaining_work():
    stop = budgets.at_boundary(spent=12.5, budget=10, remaining="audit and merge")
    assert stop == {"stop": True, "spent": 12.5, "budget": 10, "remaining": "audit and merge"}
    assert budgets.at_boundary(spent=10, budget=10, remaining="audit") is None


def check_unknown_actual_cost_stays_unknown():
    assert budgets.actual_cost([3.0, None]) is None
    assert budgets.actual_cost([3.0, 2.0]) == 5.0


def check_empty_issue_body_has_a_small_estimate_without_invented_basis():
    estimate = budgets.estimate("")
    assert estimate["size"] == "small"
    assert estimate["basis"] == {"acceptance_items": 0, "files": 0, "tags": []}


def check_unicode_acceptance_and_bare_named_file_are_counted():
    estimate = budgets.estimate("## Acceptance criteria\n- Café text stays intact\nSee README.md")
    assert estimate["basis"]["acceptance_items"] == 1
    assert estimate["basis"]["files"] == 1


def check_organization_effort_tags_are_configurable():
    settings = {"tags": {"docs": {"steps": 2}}}
    estimate = budgets.estimate("## Acceptance criteria\n- One\n- Two\n- Three\nEffort: docs", settings)
    assert estimate["basis"]["tags"] == ["docs"]
    assert estimate["size"] == "large"


def check_chain_stops_at_next_agent_boundary_after_issue_overrun():
    work = SCRATCH / "budget-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
    (work / "ledger.jsonl").write_text(json.dumps({"stage": "agent", "pr": "i73", "cost": 12, "tokens": 1200}) + "\n")
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    pc.pr_info = lambda pr: {"closingIssuesReferences": [{"number": 73}]}
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((pr, status, why))
    try:
        pc.issue_budget_check(456, "audit")
    except pc.IssueBudgetStop as exc:
        assert "spent $12.00" in str(exc)
    else:
        raise AssertionError("the audit stage should not start after the issue budget is exceeded")
    assert stopped[0][1] == "NEEDS-PERSON"
    assert "budget $10.00" in stopped[0][2] and "remaining work: audit" in stopped[0][2]


def check_issue_agent_id_stops_retry_after_issue_overrun():
    work = SCRATCH / "issue-agent-budget-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
    (work / "ledger.jsonl").write_text(json.dumps({"stage": "agent", "pr": "i73", "cost": 12, "tokens": 1200}) + "\n")
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((pr, status, why))
    try:
        pc.issue_budget_check("i73", "build")
    except pc.IssueBudgetStop as exc:
        assert "spent $12.00" in str(exc)
    else:
        raise AssertionError("issue build retry should stop when prior issue spend exceeds budget")
    assert stopped[0][1] == "NEEDS-PERSON"


def check_malformed_ledger_stops_issue_stage_with_unknown_spend():
    work = SCRATCH / "malformed-issue-budget-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
    (work / "ledger.jsonl").write_text("{ truncated ledger row\n")
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((pr, status, why))
    try:
        pc.issue_budget_check("i73", "build")
    except pc.IssueBudgetStop as exc:
        assert "cannot verify" in str(exc)
    else:
        raise AssertionError("unknown ledger spend must not be treated as zero before a budgeted stage")
    assert stopped[0][1] == "NEEDS-PERSON"


def check_missing_ledger_stops_issue_stage_with_unknown_spend():
    work = SCRATCH / "missing-issue-budget-ledger-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((pr, status, why))
    try:
        pc.issue_budget_check("i73", "build")
    except pc.IssueBudgetStop as exc:
        assert "cannot verify" in str(exc)
    else:
        raise AssertionError("missing spend history must stop before the next budgeted stage")
    assert stopped[0][1] == "NEEDS-PERSON"


def check_unreadable_issue_state_stops_issue_stage():
    work = SCRATCH / "unreadable-issue-state-budget-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text("{ truncated budget state\n")
    (work / "ledger.jsonl").write_text(json.dumps({"stage": "agent", "pr": "i73", "cost": 12, "tokens": 1200}) + "\n")
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((pr, status, why))
    try:
        pc.issue_budget_check("i73", "build")
    except pc.IssueBudgetStop as exc:
        assert "cannot verify" in str(exc)
    else:
        raise AssertionError("an unreadable budget state must stop before another agent stage")
    assert stopped[0][1] == "NEEDS-PERSON"


def check_unknown_agent_usage_stops_issue_stage():
    cases = [
        {"stage": "agent", "pr": "i73"},
        {"stage": "agent", "pr": "i73", "cost": "unknown", "tokens": 1200},
        {"stage": "agent", "pr": "i73", "cost": 12, "tokens": "unknown"},
    ]
    for index, row in enumerate(cases):
        work = SCRATCH / f"unknown-usage-budget-work-{index}"
        issue_dir = work / "issues" / "73"
        issue_dir.mkdir(parents=True)
        (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
        (work / "ledger.jsonl").write_text(json.dumps(row) + "\n")
        pc.WORK = work
        stopped = []
        pc.die = lambda pr, status, why, records=stopped: records.append((pr, status, why))
        try:
            pc.issue_budget_check("i73", "build")
        except pc.IssueBudgetStop as exc:
            assert "cannot verify" in str(exc)
        else:
            raise AssertionError("unknown agent usage must stop before the next budgeted stage")
        assert stopped[0][1] == "NEEDS-PERSON"


def check_agent_run_without_issue_attribution_stops_issue_stage():
    work = SCRATCH / "missing-agent-attribution-budget-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
    (work / "ledger.jsonl").write_text(json.dumps({"stage": "agent", "cost": 12, "tokens": 1200}) + "\n")
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((pr, status, why))
    try:
        pc.issue_budget_check("i73", "build")
    except pc.IssueBudgetStop as exc:
        assert "cannot verify" in str(exc)
    else:
        raise AssertionError("agent spend without issue attribution must stop before the next budgeted stage")
    assert stopped[0][1] == "NEEDS-PERSON"


def check_unlinked_scout_agent_does_not_block_issue_budget():
    work = SCRATCH / "unlinked-scout-budget-work"
    issue_dir = work / "issues" / "73"
    issue_dir.mkdir(parents=True)
    (issue_dir / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": 1000}}))
    (work / "ledger.jsonl").write_text(json.dumps(
        {"stage": "agent", "pr": "scout", "cost": 1, "tokens": 100}
    ) + "\n")
    pc.WORK = work
    pc.CFG.budgets["enabled"] = True
    pc.die = lambda pr, status, why: None
    pc.issue_budget_check("i73", "build")


def check_missing_or_legacy_issue_budget_state_stops_stage():
    for index, state in enumerate((None, {})):
        work = SCRATCH / f"missing-budget-state-work-{index}"
        issue_dir = work / "issues" / "73"
        issue_dir.mkdir(parents=True)
        if state is not None:
            (issue_dir / "STATE.json").write_text(json.dumps(state))
        (work / "ledger.jsonl").write_text(json.dumps(
            {"stage": "agent", "pr": "i73", "cost": 12, "tokens": 1200}
        ) + "\n")
        pc.WORK = work
        stopped = []
        pc.die = lambda pr, status, why, records=stopped: records.append((pr, status, why))
        try:
            pc.issue_budget_check("i73", "build")
        except pc.IssueBudgetStop as exc:
            assert "cannot verify" in str(exc)
        else:
            raise AssertionError("missing or legacy budget state must stop before the next agent stage")
        assert stopped[0][1] == "NEEDS-PERSON"


def check_extra_deep_testing_tag_exceeds_extra_large_ceiling():
    body = "## Acceptance criteria\n" + "".join(f"- Item {i}\n" for i in range(6))
    plain = budgets.estimate(body)
    tagged = budgets.estimate(body + "Effort: tests:extra_extra_large")
    assert tagged["usd"] > plain["usd"] or tagged["tokens"] > plain["tokens"]


def check_dry_run_issue_build_does_not_require_saved_budget_state():
    work = SCRATCH / "dry-run-missing-budget-state-work"
    pc.WORK = work
    pc.DRY = True
    pc.CFG.budgets["enabled"] = True
    pc.die = lambda pr, status, why: None
    result = pc.run_agent("build", "codex:test", work / "brief.md", work, work, "i73")
    assert result.get("dry") is True


check_plan_estimate_uses_acceptance_items_files_and_effort_tags()
check_person_size_override_wins_and_is_optional()
check_over_budget_stops_with_spend_budget_and_remaining_work()
check_unknown_actual_cost_stays_unknown()
check_empty_issue_body_has_a_small_estimate_without_invented_basis()
check_unicode_acceptance_and_bare_named_file_are_counted()
check_organization_effort_tags_are_configurable()
check_chain_stops_at_next_agent_boundary_after_issue_overrun()
check_issue_agent_id_stops_retry_after_issue_overrun()
check_malformed_ledger_stops_issue_stage_with_unknown_spend()
check_missing_ledger_stops_issue_stage_with_unknown_spend()
check_unreadable_issue_state_stops_issue_stage()
check_unknown_agent_usage_stops_issue_stage()
check_agent_run_without_issue_attribution_stops_issue_stage()
check_unlinked_scout_agent_does_not_block_issue_budget()
check_missing_or_legacy_issue_budget_state_stops_stage()
check_extra_deep_testing_tag_exceeds_extra_large_ceiling()
check_dry_run_issue_build_does_not_require_saved_budget_state()
print("issue budget tests: PASS")
