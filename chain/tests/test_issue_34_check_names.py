"""Both CLI entry points accept the same check lists as KIT_CHECKS."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "chain")]

import merge_flow

from pr_chain_kit import cli

CASES = [
    (
        'json:["package", "tests (ubuntu-latest, 3.11)"]',
        ["package", "tests (ubuntu-latest, 3.11)"],
    ),
    (r'json:["build, \"release\""]', ['build, "release"']),
    ("json:[]", []),
    ("package,ci/tests", ["package", "ci/tests"]),
    ("json:ci/tests", ["json:ci/tests"]),
]


@pytest.mark.parametrize(
    ("raw", "expected"), [*CASES, ("package, ci/tests", ["package", "ci/tests"])]
)
def test_init_writes_check_names(tmp_path, monkeypatch, raw, expected):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    answers = ["org/project", str(tmp_path), "alice", "bot", raw]
    with (
        patch("builtins.input", side_effect=answers),
        patch.object(cli.shutil, "which", return_value="tool"),
        patch.object(cli.subprocess, "run") as run,
    ):
        run.return_value.returncode = 0
        cli.init([])

    settings = json.loads((tmp_path / "pr-chain" / "config" / "settings.json").read_text())
    assert settings["accounts"]["checks"] == expected


@pytest.mark.parametrize(
    ("raw", "expected"), [*CASES, ("package, ci/tests", ["package", " ci/tests"])]
)
def test_merge_flow_passes_check_names_to_land(tmp_path, raw, expected):
    with (
        patch.object(
            merge_flow,
            "git",
            side_effect=[(0, str(tmp_path)), (0, "https://github.com/org/project.git")],
        ),
        patch.object(merge_flow, "land_window", return_value=0) as land,
    ):
        assert merge_flow.main(["--land", "42", "--checks", raw]) == 0
    assert land.call_args.args[-1] == tuple(expected)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
