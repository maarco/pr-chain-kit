"""Issue #78: init keeps valid checkout paths usable in its generated TOML."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    home = pathlib.Path(tmp) / "home"
    checkout = home / "src" / 'with"quote'
    checkout.mkdir(parents=True)
    tools = pathlib.Path(tmp) / "tools"
    tools.mkdir()
    for name in ("git", "gh", "codex"):
        tool = tools / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PATH=str(tools), PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [sys.executable, "-B", "-m", "pr_chain_kit.cli", "init"],
        check=False,
        input=f'owner/project\n{checkout}\nalice\nreview-bot\nci/tests\n',
        text=True,
        capture_output=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads((home / ".config/pr-chain/config/settings.json").read_text())
    assert config["repo"]["checkout"] == str(checkout), config
