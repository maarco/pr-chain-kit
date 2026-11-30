"""Pending board messages must remain available until the agent reads them."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import threading
import time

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

def acknowledge_messages():
    deadline = time.monotonic() + 4
    acknowledged = set()
    while time.monotonic() < deadline and len(acknowledged) < 2:
        request_dir = lock / "requests"
        ack_dir = lock / "acknowledgements"
        if request_dir.exists():
            ack_dir.mkdir(exist_ok=True)
            for path in request_dir.glob("*.json"):
                request = json.loads(path.read_text())
                if request["id"] not in acknowledged:
                    (ack_dir / f"{request['id']}.json").write_text(json.dumps({"id": request["id"]}))
                    acknowledged.add(request["id"])
        time.sleep(.01)

threading.Thread(target=acknowledge_messages, daemon=True).start()

first = board.lock_action(1580, {"action": "message", "message": "first pending request"}, "reviewer")
second = board.lock_action(1580, {"action": "message", "message": "second pending request"}, "reviewer")
assert first[0] == second[0] == 200
pending = sorted((lock / "requests").glob("*.json"))
messages = [json.loads(path.read_text())["message"] for path in pending]
assert messages == ["first pending request", "second pending request"], messages
