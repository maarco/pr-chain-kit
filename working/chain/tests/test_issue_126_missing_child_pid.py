"""A descendant that never becomes ready must fail clearly instead of passing."""
import os
import pathlib
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parents[2]
env = dict(os.environ, PR_CHAIN_TEST_CHILD_DELAY="2", PR_CHAIN_TEST_READY_TIMEOUT="0.2")
result = subprocess.run([sys.executable, "-B", str(root / "chain/tests/test_issue_70_safety.py")],
                        cwd=root, env=env, capture_output=True, text=True, timeout=20, check=False)
assert result.returncode != 0, "safety test passed without a ready descendant"
assert "agent descendant did not reach readiness" in result.stderr, result.stderr
