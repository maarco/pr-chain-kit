import importlib.util
from pathlib import Path


def _load_sweeper():
    script = Path(__file__).parents[1] / ".github" / "scripts" / "stale_pr_sweeper.py"
    spec = importlib.util.spec_from_file_location("stale_pr_sweeper", script)
    assert spec is not None and spec.loader is not None
    sweeper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sweeper)
    return sweeper


def test_main_sweeps_pr_with_oversized_issue_reference(monkeypatch, capsys) -> None:
    sweeper = _load_sweeper()
    pr = {
        "number": 560,
        "title": "Oversized reference",
        "body": "Refs #" + "9" * 5000,
        "createdAt": "2000-01-01T00:00:00Z",
        "commits": [],
        "reviews": [],
        "labels": [],
        "isDraft": False,
    }
    monkeypatch.setattr(sweeper, "fetch_open_prs", lambda repo: [pr])

    assert sweeper.main(["--repo", "owner/repo", "--dry-run"]) == 0

    output = capsys.readouterr().out
    assert "| #560 | no | Oversized reference | none |" in output
