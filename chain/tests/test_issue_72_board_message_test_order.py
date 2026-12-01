"""Message acknowledgement tests must not affect the queue test timeout."""
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_message_ack_and_queue_tests_run_together():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-x",
            "-p",
            "no:cacheprovider",
            str(ROOT / "chain/tests/test_issue_72_board_message_ack.py"),
            str(ROOT / "chain/tests/test_issue_72_board_message_queue.py"),
        ],
        cwd=ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
