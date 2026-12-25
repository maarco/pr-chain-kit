"""Collecting the standalone agent environment script must not contaminate batch landing."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_agent_env_collection_does_not_change_batch_workdir():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "chain/tests/test_agent_env.py",
            "chain/tests/test_batch_land.py",
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    test_agent_env_collection_does_not_change_batch_workdir()
