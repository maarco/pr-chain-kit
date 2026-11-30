"""Keep the remote path boundary test runnable as a direct script."""
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
test = root / "chain" / "tests" / "test_remote_path_boundary.py"
try:
    subprocess.run(
        [sys.executable, "-B", str(test)],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
except subprocess.CalledProcessError as error:
    raise AssertionError((error.stdout or "") + (error.stderr or "")) from error
print("PASS: remote path boundary test runs directly")
