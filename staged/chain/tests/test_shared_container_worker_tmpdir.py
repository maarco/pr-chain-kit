"""Keep the container preflight's Unix socket path below platform limits."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEST = ROOT / "chain/tests/test_shared_container_worker.py"

with tempfile.TemporaryDirectory(prefix="pr-chain-short-root-", dir="/tmp") as short_root:
    long_tmpdir = Path(short_root) / ("t" * 84)
    long_tmpdir.mkdir()
    env = {
        **os.environ,
        "TMPDIR": str(long_tmpdir),
        "TEMP": str(long_tmpdir),
        "TMP": str(long_tmpdir),
    }
    result = subprocess.run(
        [sys.executable, "-B", str(TEST)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]

print("long temp directory: container worker tests passed")
