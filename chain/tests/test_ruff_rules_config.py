"""Ruff's rule set is pinned across versions."""
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
with (ROOT / "pyproject.toml").open("rb") as config_file:
    config = tomllib.load(config_file)

selected = config.get("tool", {}).get("ruff", {}).get("lint", {}).get("select", [])
assert selected == ["E4", "E7", "E9", "F"], selected
print("test_ruff_rules_config: PASS (E4, E7, E9 and F selected)")
