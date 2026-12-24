"""Issue #538: blank required check names are invalid configuration."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config


@pytest.mark.parametrize("raw", ['json:[""]', 'json:[" ", "CI"]'])
def test_json_required_checks_reject_blank_names(raw: str) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        config.parse_required_checks(raw)


@pytest.mark.parametrize("checks", [[""], ["  "]])
def test_settings_reject_blank_required_check_names(checks: list[str]) -> None:
    cfg = config.Cfg()
    with pytest.raises(SystemExit, match="accounts.checks"):
        cfg.load(
            {"accounts": {"checks": checks}},
            env={},
            near=config.UNSET,
            fallback=config.UNSET,
        )
