"""Stop agents: macOS raises EPERM from killpg when the group holds only an exited leader nobody has reaped."""
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = tempfile.mkdtemp(prefix="kill-eperm-work-")
atexit.register(shutil.rmtree, WORK, True)
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = WORK
loader = importlib.machinery.SourceFileLoader("board_kill_eperm", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_kill_eperm", loader))
loader.exec_module(board)


def denied(pgid, sig):
    raise PermissionError(1, "Operation not permitted")


real_killpg, real_platform = os.killpg, sys.platform
os.killpg = denied
try:
    sys.platform = "darwin"
    board._kill_process_group(4242)  # the group is already exiting: nothing is left to stop
    sys.platform = "linux"
    try:
        board._kill_process_group(4242)
    except PermissionError:
        pass
    else:
        raise AssertionError("on Linux EPERM is a real permission problem and must be raised")
finally:
    os.killpg, sys.platform = real_killpg, real_platform
print("ok")
