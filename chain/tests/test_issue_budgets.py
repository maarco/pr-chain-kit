"""Per-issue spend budgets: estimation, overrides, stage stops, and unknown actuals."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import budgets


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


check_plan_estimate_uses_acceptance_items_files_and_effort_tags()
check_person_size_override_wins_and_is_optional()
check_over_budget_stops_with_spend_budget_and_remaining_work()
check_unknown_actual_cost_stays_unknown()
check_empty_issue_body_has_a_small_estimate_without_invented_basis()
check_unicode_acceptance_and_bare_named_file_are_counted()
print("issue budget tests: PASS")
