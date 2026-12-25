"""Collecting the standalone agent environment script must not contaminate batch landing."""
import os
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
        # Without this the batch file exits at import on macOS; collecting it is fast there too.
        env={**os.environ, "PR_CHAIN_SLOW_TESTS": "1"},
        capture_output=True,
        check=False,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_batch_land_collection_on_macos_skips_only_slow_scenarios():
    code = "\n".join(
        [
            "import os, sys",
            "os.environ.pop('PR_CHAIN_SLOW_TESTS', None)",
            "sys.platform = 'darwin'",
            "sys.argv = [",
            "    'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider',",
            "    'chain/tests/test_agent_env.py', 'chain/tests/test_batch_land.py',",
            "]",
            "import pytest",
            "raise SystemExit(pytest.main())",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=ROOT,
        env={**os.environ, "PR_CHAIN_SLOW_TESTS": ""},
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    test_agent_env_collection_does_not_change_batch_workdir()
