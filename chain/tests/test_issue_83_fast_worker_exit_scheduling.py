"""A delayed recovery hook must wait until its child has been reaped."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "chain/tests/test_issue_83_fast_worker_exit.py"


def test_worker_identity_is_read_after_delayed_child_exit():
    source = SOURCE.read_text().replace("exit 0\\n\")", "sleep 3\\nexit 0\\n\")", 1)
    assert source != SOURCE.read_text(), "probe did not lengthen the worker"
    code = (f"exec(compile(__import__('sys').stdin.read(), {str(SOURCE)!r}, 'exec'), "
            f"{{'__file__': {str(SOURCE)!r}}})")
    env = dict(os.environ, HOME=tempfile.mkdtemp(prefix="issue83-sched-home-"))
    result = subprocess.run([sys.executable, "-B", "-c", code], input=source, text=True,
                            cwd=ROOT, env=env, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    test_worker_identity_is_read_after_delayed_child_exit()
    print("ok   worker identity is read after delayed child exit")
