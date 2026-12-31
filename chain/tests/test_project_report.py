"""Project report exports preserve missing measurements and summarize outcomes."""
import csv
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import report


def fixture_work(tmp_path: Path) -> Path:
    rows = [
        {"issue": 7, "stage": "build", "pr": 70, "secs": 60},
        {"pr": 70, "stage": "agent", "role": "review", "model": "codex:test", "secs": 120, "cost": None, "tokens": None},
        {"pr": 70, "stage": "verdict", "kind": "review", "verdict": "FAIL"},
        {"pr": 70, "stage": "agent", "role": "fix", "model": "codex:test", "secs": 180, "cost": 0.25, "tokens": 10},
        {"pr": 70, "stage": "end", "status": "MERGED"},
        {"pr": 71, "stage": "agent", "role": "review", "model": "unknown", "secs": 20, "cost": None},
        {"pr": 71, "stage": "end", "status": "RESTING"},
    ]
    (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    return tmp_path


def test_csv_export_labels_unknown_cost_and_effort(tmp_path):
    work = fixture_work(tmp_path)
    output = io.StringIO()

    assert report.run(work, use_git=False, export="csv", out=output) == 0

    result = output.getvalue()
    assert "issue,pr,size,model,role,effort_actual_seconds,effort_estimate_seconds,cost_actual_usd,cost_estimate_usd,cost_status,outcome,rework" in result
    assert "7,70,unknown,codex:test,review,120,unknown,unknown,unknown,unknown,MERGED,true" in result
    assert "unknown,71,unknown,unknown,review,20,unknown,unknown,unknown,unknown,RESTING,false" in result


def test_markdown_export_summarizes_success_and_rework(tmp_path):
    work = fixture_work(tmp_path)
    output = io.StringIO()

    assert report.run(work, use_git=False, export="markdown", out=output) == 0

    result = output.getvalue()
    assert "Success rate: 1 of 2 (50%)" in result
    assert "Rework rate: 1 of 2 (50%)" in result
    assert "Unknown actual costs: 2 agent runs" in result
    assert "Issue #7" in result


def test_markdown_export_handles_list_model_value(tmp_path):
    (tmp_path / "ledger.jsonl").write_text(json.dumps({
        "stage": "agent", "model": ["x"], "role": "review", "pr": 7,
        "ts": "2026-01-01T00:00:00Z",
    }) + "\n")
    output = io.StringIO()

    assert report.run(tmp_path, export="markdown", use_git=False, out=output) == 0

    assert "- ['x'] / review: 1 runs;" in output.getvalue()


def test_markdown_export_handles_object_role_value(tmp_path):
    (tmp_path / "ledger.jsonl").write_text(json.dumps({
        "stage": "agent", "model": "codex", "role": {"unexpected": "object"}, "pr": 1,
        "ts": "2026-01-01T00:00:00+00:00",
    }) + "\n")
    output = io.StringIO()

    assert report.run(tmp_path, use_git=False, export="markdown", out=output) == 0

    assert "- codex / {'unexpected': 'object'}: 1 runs;" in output.getvalue()


def test_markdown_export_labels_all_unknown_group_spend_as_unknown():
    rows = report.project_rows([
        {"pr": 73, "stage": "agent", "role": "review", "model": "model-x", "secs": 4, "cost": None},
    ])

    result = report.render_project_markdown(rows)

    assert "- Issue #unknown: 1 agent runs; actual effort 4s; actual spend unknown; 1 unknown costs; estimates and size unknown" in result
    assert "- model-x / review: 1 runs; actual effort 4s; actual spend unknown; 1 unknown costs" in result


def test_digit_string_pr_ids_keep_issue_outcome_and_rework_associations():
    rows = report.project_rows([
        {"pr": "70", "issue": 7, "stage": "build"},
        {"pr": "70", "stage": "agent", "role": "review", "secs": 9, "cost": 0.5},
        {"pr": "70", "stage": "verdict", "kind": "review", "verdict": "FAIL"},
        {"pr": "70", "stage": "end", "status": "MERGED"},
    ])

    assert rows == [{
        "issue": 7, "pr": 70, "size": "unknown", "model": "unknown", "role": "review",
        "effort_actual_seconds": 9, "effort_estimate_seconds": "unknown", "cost_actual_usd": 0.5,
        "cost_estimate_usd": "unknown", "cost_status": "known", "outcome": "MERGED", "rework": "true",
    }]


def test_issue_builder_agent_rows_resolve_linked_pr_outcomes():
    rows = report.project_rows([
        {"pr": "i7", "stage": "agent", "role": "build", "model": "model-x", "secs": 60, "cost": 0.5},
        {"issue": 7, "stage": "build", "pr": 70},
        {"pr": 70, "stage": "agent", "role": "review", "model": "model-x", "secs": 120, "cost": 0.2},
        {"pr": 70, "stage": "end", "status": "MERGED"},
    ])

    assert rows[0]["issue"] == 7
    assert rows[0]["pr"] == 70
    assert rows[0]["outcome"] == "MERGED"


def test_issue_builder_agent_rows_resolve_shared_end_outcomes(tmp_path):
    work = tmp_path
    rows = [
        {"pr": "i7", "stage": "agent", "role": "build", "model": "model-x", "secs": 60, "cost": 0.5},
        {"issue": 7, "stage": "build", "pr": 70},
        {"pr": 70, "stage": "shared-end", "status": "MERGED"},
    ]
    (work / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    output = io.StringIO()

    assert report.run(work, use_git=False, export="csv", out=output) == 0

    exported = list(csv.DictReader(output.getvalue().splitlines()))
    assert (exported[0]["pr"], exported[0]["outcome"]) == ("70", "MERGED")


def test_live_issue_builder_attempt_does_not_inherit_previous_pr():
    rows = report.project_rows([
        {"issue": 7, "stage": "build", "pr": 70},
        {"pr": 70, "stage": "end", "status": "MERGED"},
        {"issue": 7, "stage": "issue-start"},
        {"pr": "i7", "stage": "agent", "role": "build", "secs": 60},
    ])

    assert (rows[0]["pr"], rows[0]["outcome"]) == ("unknown", "unknown")


def test_legacy_live_issue_builder_attempt_does_not_inherit_previous_pr():
    rows = report.project_rows([
        {"issue": 7, "stage": "build", "pr": 70},
        {"pr": 70, "stage": "end", "status": "MERGED"},
        {"pr": "i7", "stage": "agent", "role": "build", "secs": 60},
    ])

    assert (rows[0]["pr"], rows[0]["outcome"]) == ("unknown", "unknown")


def test_failed_issue_builder_attempt_does_not_inherit_retry_pr():
    rows = report.project_rows([
        {"pr": "i7", "stage": "agent", "role": "build"},
        {"issue": 7, "stage": "issue-end", "status": "BUILD-FAILED"},
        {"pr": "i7", "stage": "agent", "role": "build"},
        {"issue": 7, "stage": "build", "pr": 70},
        {"pr": 70, "stage": "end", "status": "MERGED"},
    ])

    assert (rows[0]["pr"], rows[0]["outcome"]) == ("unknown", "unknown")
    assert (rows[1]["pr"], rows[1]["outcome"]) == (70, "MERGED")


def test_interrupted_issue_builder_attempt_does_not_inherit_retry_pr():
    rows = report.project_rows([
        {"issue": 7, "stage": "issue-start"},
        {"pr": "i7", "stage": "agent", "role": "build"},
        {"issue": 7, "stage": "issue-start"},
        {"pr": "i7", "stage": "agent", "role": "build"},
        {"issue": 7, "stage": "build", "pr": 70},
        {"issue": 7, "stage": "issue-end", "status": "PR-OPENED", "pr": 70},
        {"pr": 70, "stage": "end", "status": "MERGED"},
    ])

    assert [(row["pr"], row["outcome"]) for row in rows] == [
        ("unknown", "unknown"), (70, "MERGED"),
    ]


def test_repeated_issue_builds_keep_agent_rows_with_each_linked_pr():
    rows = report.project_rows([
        {"pr": "i7", "stage": "agent", "role": "build", "cost": 0.5},
        {"issue": 7, "stage": "build", "pr": 70},
        {"pr": 70, "stage": "end", "status": "MERGED"},
        {"pr": "i7", "stage": "agent", "role": "build", "cost": 0.6},
        {"issue": 7, "stage": "build", "pr": 71},
        {"pr": 71, "stage": "end", "status": "CLOSED"},
    ])

    assert [(row["pr"], row["outcome"]) for row in rows] == [(70, "MERGED"), (71, "CLOSED")]


def test_csv_export_marks_huge_integer_cost_unknown(tmp_path):
    work = tmp_path
    (work / "ledger.jsonl").write_text(json.dumps({
        "stage": "agent", "role": "build", "cost": 10**1000,
    }) + "\n")
    output = io.StringIO()

    assert report.run(work, use_git=False, export="csv", out=output) == 0

    assert "unknown,unknown,unknown,unknown,build,unknown,unknown,unknown,unknown,unknown,unknown,false" in output.getvalue()


def test_csv_export_marks_huge_integer_effort_unknown(tmp_path):
    work = tmp_path
    (work / "ledger.jsonl").write_text(json.dumps({
        "stage": "agent", "role": "build", "secs": 10**1000, "cost": 0.25,
    }) + "\n")
    output = io.StringIO()

    assert report.run(work, use_git=False, export="csv", out=output) == 0

    assert "unknown,unknown,unknown,unknown,build,unknown,unknown,0.25,unknown,known,unknown,false" in output.getvalue()


def test_exports_treat_negative_measurements_as_unknown(tmp_path):
    entries = [
        {"pr": 12, "stage": "agent", "cost": -5.0, "secs": -60},
        {"pr": 12, "stage": "agent", "cost": 0, "secs": 0},
        {"pr": 12, "stage": "agent", "cost": 2.5, "secs": 30},
        {"pr": 13, "stage": "agent", "cost": -1, "secs": -1},
        {"pr": 14, "stage": "agent"},
    ]
    (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in entries) + "\n")
    csv_output = io.StringIO()
    markdown_output = io.StringIO()

    assert report.run(tmp_path, use_git=False, export="csv", out=csv_output) == 0
    assert report.run(tmp_path, use_git=False, export="markdown", out=markdown_output) == 0

    csv_rows = list(csv.DictReader(io.StringIO(csv_output.getvalue())))
    assert [(row["effort_actual_seconds"], row["cost_actual_usd"], row["cost_status"]) for row in csv_rows] == [
        ("unknown", "unknown", "unknown"), ("0", "0", "known"), ("30", "2.5", "known"),
        ("unknown", "unknown", "unknown"), ("unknown", "unknown", "unknown"),
    ]
    result = markdown_output.getvalue()
    assert "Unknown actual costs: 3 agent runs" in result
    assert "actual effort 30s; actual spend $2.5000; 3 unknown costs" in result


def test_markdown_export_labels_all_unknown_effort_as_unknown(tmp_path):
    (tmp_path / "ledger.jsonl").write_text(json.dumps({
        "stage": "agent", "cost": -5, "secs": -60,
    }) + "\n")
    output = io.StringIO()

    assert report.run(tmp_path, use_git=False, export="markdown", out=output) == 0

    assert "actual effort unknown; actual spend unknown; 1 unknown costs" in output.getvalue()


def test_rework_requires_a_shared_identifier():
    rows = report.project_rows([
        {"stage": "verdict", "kind": "review", "verdict": "FAIL"},
        {"pr": None, "stage": "fix"},
        {"pr": "", "stage": "ui-fix"},
        {"stage": "agent", "model": "missing"},
        {"pr": None, "stage": "agent", "model": "null"},
        {"pr": "", "stage": "agent", "model": "empty"},
        {"pr": 70, "stage": "agent", "model": "pr"},
        {"pr": "i7", "stage": "agent", "model": "issue"},
        {"pr": "70", "stage": "verdict", "kind": "review", "verdict": "FAIL"},
        {"pr": "70", "stage": "verdict", "kind": "review", "verdict": "FAIL"},
        {"pr": "i7", "stage": "land-fix"},
    ])

    assert [(row["model"], row["rework"]) for row in rows] == [
        ("missing", "false"), ("null", "false"), ("empty", "false"),
        ("pr", "true"), ("issue", "true"),
    ]


def test_csv_export_treats_unicode_digit_issue_keys_as_unknown(tmp_path):
    entries = [
        {"stage": "build", "pr": "i²", "issue": 7},
        {"stage": "agent", "pr": "i²", "role": "build", "model": "model-x", "secs": 9, "cost": 0.5},
        {"stage": "end", "pr": "i²", "status": "BLOCKED"},
    ]
    (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in entries) + "\n")
    output = io.StringIO()

    assert report.run(tmp_path, use_git=False, export="csv", out=output) == 0

    rows = list(csv.DictReader(io.StringIO(output.getvalue())))
    assert rows == [{
        "issue": "unknown", "pr": "unknown", "size": "unknown", "model": "model-x", "role": "build",
        "effort_actual_seconds": "9", "effort_estimate_seconds": "unknown", "cost_actual_usd": "0.5",
        "cost_estimate_usd": "unknown", "cost_status": "known", "outcome": "unknown", "rework": "false",
    }]


def test_csv_export_treats_overlong_ascii_issue_keys_as_unknown(tmp_path):
    issue_key = "i" + "7" * 5000
    entries = [
        {"stage": "build", "pr": issue_key, "issue": 7},
        {"stage": "agent", "pr": issue_key, "role": "build", "model": "model-x", "secs": 9, "cost": 0.5},
        {"stage": "end", "pr": issue_key, "status": "BLOCKED"},
    ]
    (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in entries) + "\n")
    output = io.StringIO()

    assert report.run(tmp_path, use_git=False, export="csv", out=output) == 0

    rows = list(csv.DictReader(io.StringIO(output.getvalue())))
    assert rows == [{
        "issue": "unknown", "pr": "unknown", "size": "unknown", "model": "model-x", "role": "build",
        "effort_actual_seconds": "9", "effort_estimate_seconds": "unknown", "cost_actual_usd": "0.5",
        "cost_estimate_usd": "unknown", "cost_status": "known", "outcome": "unknown", "rework": "false",
    }]


def test_since_csv_export_keeps_issue_attribution_from_older_build_row(tmp_path, monkeypatch):
    now = report._epoch("2026-12-22T12:00:00")
    monkeypatch.setattr(report.time, "time", lambda: now)
    entries = [
        {"ts": "2026-12-14T12:00:00", "issue": 7, "stage": "build", "pr": 70},
        {"ts": "2026-12-14T12:00:00", "stage": "agent", "pr": 70, "role": "build", "model": "old", "secs": 10},
        {"ts": "2026-12-22T12:00:00", "stage": "agent", "pr": 70, "role": "review", "model": "recent", "secs": 30},
    ]
    (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in entries) + "\n")
    output = io.StringIO()

    assert report.run(tmp_path, use_git=False, since_days=7, export="csv", out=output) == 0

    rows = list(csv.DictReader(io.StringIO(output.getvalue())))
    assert [(row["issue"], row["pr"], row["model"]) for row in rows] == [("7", "70", "recent")]


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
