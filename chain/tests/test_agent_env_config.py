#!/usr/bin/env python3
"""Agent environment configuration must be a TOML table."""
import json
import os
import subprocess
import sys
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]

command = [sys.executable, "-B", "-c", "import config; print(config.configure_standalone().agent_env)"]
env = {**os.environ, "PYTHONPATH": str(ROOT / "chain")}

for value in ('"bad"', '[]', '[["KEY", "value"]]', '42', 'true'):
    env["PR_CHAIN_CONFIG"] = fixture_config.make({"agent": {"env": json.loads(value)}})
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert result.stderr.strip() == "pr-chain.toml [agent].env must be a table", result.stderr
    assert not result.stdout

for settings, expected in (({}, "{}"), ({"agent": {"env": {}}}, "{}"),
                           ({"agent": {"env": {"KEY": "välue"}}}, "{'KEY': 'välue'}")):
    env["PR_CHAIN_CONFIG"] = fixture_config.make(settings)
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected

print("agent environment configuration: ok")
