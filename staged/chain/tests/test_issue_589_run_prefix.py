"""Issue #589: repo.run_prefix must be an array of strings."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config


def load_run_prefix(run_prefix):
    cfg = config.Cfg()
    cfg.load({"repo": {"run_prefix": run_prefix}}, env={}, near=config.UNSET, fallback=config.UNSET)
    return cfg.run_prefix


for value in ("uv run", ["uv", 1], None):
    try:
        load_run_prefix(value)
    except SystemExit as exc:
        assert "repo.run_prefix" in str(exc), exc
    else:
        raise AssertionError(f"invalid repo.run_prefix accepted: {value!r}")

expected = ["uv", "run", "--project", "{wt}"]
assert load_run_prefix(expected) == expected
assert load_run_prefix([]) == []

print("repo.run_prefix must be an array of strings: ok")
