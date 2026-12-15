#!/usr/bin/env python3
"""Agent environment configuration must be a TOML table."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory() as tmp:
    config_path = Path(tmp) / "config.toml"
    command = [sys.executable, "-B", "-c", "import config; print(config.configure_standalone().agent_env)"]
    env = {**os.environ, "PR_CHAIN_CONFIG": str(config_path), "PYTHONPATH": str(ROOT / "chain")}

    for value in ('"bad"', '[]', '[["KEY", "value"]]', '42', 'true'):
        config_path.write_text(f"[agent]\nenv = {value}\n", encoding="utf-8")
        result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
        assert result.returncode != 0
        assert result.stderr.strip() == "pr-chain.toml [agent].env must be a table", result.stderr
        assert not result.stdout

    for content, expected in (("", "{}"), ("[agent]\nenv = {}\n", "{}"),
                              ('[agent.env]\nKEY = "välue"\n', "{'KEY': 'välue'}")):
        config_path.write_text(content, encoding="utf-8")
        result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected

print("agent environment configuration: ok")
