"""Malformed ledger data should not crash issue spend simulation."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chain.spend_simulate import estimate


def test_non_object_ledger_rows_are_skipped(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        json.dumps(["not", "a", "row"]) + "\n"
        + json.dumps({"stage": "agent", "role": "build", "tokens": 100}) + "\n"
    )
    result = estimate([12], ledger, {}, review_rounds=1)
    assert result["samples"]["build"] == [{"stage": "agent", "role": "build", "tokens": 100}]


def test_non_hashable_role_is_skipped(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"stage": "agent", "role": [], "tokens": 1}) + "\n")
    result = estimate([12], ledger, {})
    assert result["samples"]["build"] == []


def test_non_finite_metric_is_not_usable(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    rows = [{"stage": "agent", "role": "build", "tokens": value} for value in (1, 2, float("inf"))]
    ledger.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    result = estimate([12], ledger, {}, review_rounds=1)
    assert result["totals"]["tokens"] is None


@pytest.mark.parametrize(
    ("key", "issue_numbers"),
    (("tokens", [12, 13]), ("cost", [12]), ("secs", [12, 13])),
)
def test_finite_metric_that_overflows_during_scaling_is_unknown(tmp_path, key, issue_numbers):
    ledger = tmp_path / "ledger.jsonl"
    rows = [{"stage": "agent", "role": "build", key: 1e308} for _ in range(3)]
    ledger.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    result = estimate(issue_numbers, ledger, {}, review_rounds=1)
    assert result["totals"][key] is None


def test_sandbox_launch_failures_do_not_support_elapsed_time(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    rows = [
        {"stage": "agent", "role": role, "rc": 125, "secs": 0, "sandbox_error": "runner unavailable"}
        for role in ("build", "review", "fix", "gate") for _ in range(3)
    ]
    ledger.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    result = estimate([12], ledger, {})
    assert result["totals"]["secs"] is None


if __name__ == "__main__":  # CI runs every test file as a script
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
