"""The standalone board proof removes its temporary work directory."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_steward_board_proof_cleans_temporary_work_directory():
    with tempfile.TemporaryDirectory(prefix="steward-board-test-") as scratch:
        env = {**os.environ, "TMPDIR": scratch, "TEMP": scratch, "TMP": scratch}
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "chain/tests/test_steward_board.py")],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        leftovers = list(Path(scratch).iterdir())
        assert not leftovers, f"board proof left a temporary work directory: {leftovers}"
