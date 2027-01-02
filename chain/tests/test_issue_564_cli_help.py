"""CLI help stays available before a pr-chain config has been created."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def check_help(entry, args, usage, option):
    with tempfile.TemporaryDirectory() as config_home:
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("KIT_", "PR_CHAIN_"))
        }
        env["XDG_CONFIG_HOME"] = config_home
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / entry), *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{entry}: {result.stderr.strip()}"
        assert usage in result.stdout
        assert option in result.stdout
        assert "no configuration yet" not in result.stderr


check_help("bin/pr-chain", ["--help"], "config.json", "PR_CHAIN_CONFIG")
check_help("bin/pr-chain", ["--help"], "starter template", "pr-chain.toml")
check_help("bin/pr-chain", ["report", "--help"], "usage: pr-chain report", "--since DAYS")
check_help("bin/worktree-janitor", ["--help"], "usage: worktree-janitor", "--apply")
