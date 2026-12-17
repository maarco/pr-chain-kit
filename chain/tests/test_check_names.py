#!/usr/bin/env python3
"""Check names with commas survive config loading and agent-kit environment setup."""
import importlib
import os
import sys
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "chain"), str(root / "agent-kit")]
import config
import fixture_config

invalid = config.Cfg()
try:
    invalid.load({"accounts": {"checks": "ci/tests"}}, env={}, near=config.UNSET, fallback=config.UNSET)
except SystemExit as exc:
    assert "accounts.checks" in str(exc), exc
else:
    raise AssertionError(f"scalar accounts.checks accepted: {invalid.checks!r}")

names = ["package", "tests (ubuntu-latest, 3.11)"]
data = tomllib.loads('''
[accounts]
checks = ["package", "tests (ubuntu-latest, 3.11)"]
''')
cfg = config.Cfg()
cfg.load(data, env={}, near=config.UNSET, fallback=config.UNSET)
assert cfg.checks == tuple(names), cfg.checks

config.CFG = cfg
config.CONFIGURED = False
config.CFG_PATH = Path(fixture_config.path())
os.environ.pop("KIT_CHECKS", None)
config.kit_env_defaults()
kit = importlib.import_module("kit")
assert kit.CHECKS == tuple(names), kit.CHECKS

single = config.Cfg()
single.load({"accounts": {"checks": ["ci/tests"]}}, env={}, near=config.UNSET, fallback=config.UNSET)
kit.configure(single)
results = kit.check_results([{"name": "ci/tests", "conclusion": "SUCCESS"}])
assert kit.CHECKS == ("ci/tests",), kit.CHECKS
assert results.get("ci/tests") == "SUCCESS", results

os.environ["KIT_CHECKS"] = "package,ci/tests"
importlib.reload(kit)
assert kit.CHECKS == ("package", "ci/tests"), kit.CHECKS

for raw, expected in (
    ('json:ci/tests', ("json:ci/tests",)),
    ('json:["a, b","c"]', ("a, b", "c")),
):
    os.environ["KIT_CHECKS"] = raw
    importlib.reload(kit)
    assert kit.CHECKS == expected, (raw, kit.CHECKS)

    cfg = config.Cfg()
    cfg.load(data, env={"KIT_CHECKS": raw}, near=config.UNSET, fallback=config.UNSET)
    assert cfg.checks == expected, (raw, cfg.checks)

print("check names with commas: ok")
