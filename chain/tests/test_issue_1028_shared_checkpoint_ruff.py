"""The shared checkpoint module passes Ruff without E731 assignments."""
import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
candidates = (os.environ.get("KIT_PYTHON"), sys.executable, shutil.which("python3"))
ruff_python = None
for candidate in candidates:
    if candidate and subprocess.run(
        [candidate, "-m", "ruff", "--version"], capture_output=True, check=False,
    ).returncode == 0:
        ruff_python = candidate
        break

if ruff_python is None:
    print("skip test_issue_1028_shared_checkpoint_ruff: no Python with Ruff (set KIT_PYTHON)")
    raise SystemExit(0)

result = subprocess.run(
    [ruff_python, "-m", "ruff", "check", str(ROOT / "chain/shared_checkpoint.py")],
    capture_output=True,
    check=False,
    text=True,
)
assert result.returncode == 0, result.stdout + result.stderr
print("test_issue_1028_shared_checkpoint_ruff: PASS (shared_checkpoint.py passes Ruff)")
