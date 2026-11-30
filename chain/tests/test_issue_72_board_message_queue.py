"""Pending board messages must remain available until the agent reads them."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="message-queue-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_queue", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_queue", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
(lock / "pid").write_text(str(os.getpid()))
(lock / "agent-pid").write_text(str(os.getpid()))

first = board.lock_action(1580, {"action": "message", "message": "first pending request"}, "reviewer")
second = board.lock_action(1580, {"action": "message", "message": "second pending request"}, "reviewer")
assert first[0] == second[0] == 200
pending = sorted((lock / "requests").glob("*.json"))
messages = [json.loads(path.read_text())["message"] for path in pending]
assert messages == ["first pending request", "second pending request"], messages
