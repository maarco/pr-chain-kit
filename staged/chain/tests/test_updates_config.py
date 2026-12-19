#!/usr/bin/env python3
"""`pr-chain updates enable|disable` writes updates.enabled into the configuration folder, and the loop reads it fresh."""
import json
import os
import sys
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "chain")]
manifest = Path(fixture_config.make())
os.environ["PR_CHAIN_CONFIG"] = str(manifest)

import config  # noqa: E402
from pr_chain_kit import updates  # noqa: E402

config.configure_standalone()
settings = manifest.parent / "settings.json"
assert config.updates_enabled() is False, "updates are off until someone turns them on"
updates.set_enabled(True)
assert json.loads(settings.read_text())["updates"]["enabled"] is True
assert config.updates_enabled() is True, "the switch is read fresh, with no reload"
updates.set_enabled(False)
assert json.loads(settings.read_text())["updates"]["enabled"] is False
assert config.updates_enabled() is False
before = json.loads(settings.read_text())
before.pop("updates")
updates.set_enabled(True)
after = json.loads(settings.read_text())
after.pop("updates")
assert after == before, "no other setting changes"

os.environ["PR_CHAIN_CONFIG"] = str(manifest.parent / "pr-chain.toml")
try:
    updates.set_enabled(True)
except SystemExit as stop:
    assert "configuration folder" in str(stop)
else:
    raise AssertionError("a path that is not a config.json must be refused")
print("updates config: enable/disable/fresh read/other settings kept/non-folder refused: ok")
