"""The malformed in-flight recovery test must run as a direct CI script."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "chain/tests/test_issue_83_malformed_inflight_record.py"

result = subprocess.run(
    [sys.executable, "-B", str(TARGET)],
    cwd=ROOT,
    capture_output=True,
    check=False,
    text=True,
    timeout=120,
)
if result.returncode:
    raise AssertionError(result.stdout + result.stderr)
