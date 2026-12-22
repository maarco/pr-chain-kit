"""A missing optional Ruff dependency does not make the test suite fail."""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
has_ruff = subprocess.run(
    [sys.executable, "-m", "ruff", "--version"], capture_output=True, check=False,
).returncode == 0
if has_ruff:
    print("skip test_ruff_precommit_optional: current Python has Ruff")
    sys.exit(0)

result = subprocess.run(
    [sys.executable, "-B", str(ROOT / "chain/tests/test_ruff_precommit.py")],
    capture_output=True,
    check=False,
    text=True,
)
assert result.returncode == 0, result.stderr
assert "test_ruff_precommit: PASS" in result.stdout or "skip test_ruff_precommit:" in result.stdout, result.stdout
print("test_ruff_precommit_optional: PASS (missing Ruff handled)")
