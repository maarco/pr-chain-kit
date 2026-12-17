"""A slow descendant startup must not consume the timeout under test."""
import os
import pathlib
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parents[2]
env = dict(os.environ, PR_CHAIN_TEST_CHILD_DELAY="2")
result = subprocess.run([sys.executable, "-B", str(root / "chain/tests/test_issue_70_safety.py")],
                        cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False)
assert result.returncode == 0, (result.stdout, result.stderr)
