"""Custom messages are delivered only after the agent acknowledges them."""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="message-ack-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
previous_timeout = os.environ.get("PR_CHAIN_REQUEST_TIMEOUT")
os.environ["PR_CHAIN_REQUEST_TIMEOUT"] = "0.1"
loader = importlib.machinery.SourceFileLoader("board_message_ack", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_message_ack", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
(lock / "pid").write_text(str(os.getpid()))
(lock / "agent-pid").write_text(str(os.getpid()))
try:
    status, result = board.lock_action(1580, {"action": "message", "message": "please change X"}, "reviewer")
    assert status == 504 and "timed out" in result["error"], (status, result)
    assert not list((lock / "acknowledgements").glob("*.json"))
finally:
    shutil.rmtree(WORK, ignore_errors=True)
    if previous_timeout is None:
        os.environ.pop("PR_CHAIN_REQUEST_TIMEOUT", None)
    else:
        os.environ["PR_CHAIN_REQUEST_TIMEOUT"] = previous_timeout
print("unacknowledged message timed out")
