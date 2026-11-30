"""Board lock controls and request delivery use only a scratch work folder."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="lockswork--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
l = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", l)); l.exec_module(bd)
bd.WORK = WORK

# A lock file with a dead PID is stale and must not appear as an active lock.
(WORK / "locks/1580").mkdir(parents=True)
(WORK / "locks/1580/pid").write_text("999999999")
assert bd.lock_info(1580)["locked"] is False

# Active lock info exposes a safe status; actions are request files with no shell execution.
lock = WORK / "locks/1580"
lock.mkdir(parents=True, exist_ok=True)
(lock / "pid").write_text(str(os.getpid()))
(lock / "agent-pid").write_text(str(os.getpid()))
info = bd.lock_info(1580)
assert info["locked"] is True and info["agent_running"] is True
def acknowledge_message():
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            request = json.loads((lock / "request.json").read_text())
            if request.get("action") == "message":
                ack_dir = lock / "acknowledgements"
                ack_dir.mkdir(exist_ok=True)
                (ack_dir / f"{request['id']}.json").write_text(json.dumps({"id": request["id"]}))
                return
        except (OSError, ValueError):
            time.sleep(.01)
threading.Thread(target=acknowledge_message, daemon=True).start()
status, out = bd.lock_action(1580, {"action": "message", "message": "Please save Ω changes"}, "maintainer")
assert status == 200 and out["saved"] == "delivered"
request = json.loads((lock / "request.json").read_text())
assert request["action"] == "message" and request["message"] == "Please save Ω changes"
(lock / "agent-pid").write_text("999999999")
status, out = bd.lock_action(1580, {"action": "message", "message": "too late"}, "maintainer")
assert status == 409 and "already exited" in out["error"]
(lock / "agent-pid").write_text(str(os.getpid()))
status, out = bd.lock_action(1580, {"action": "stop"}, "maintainer")
assert status == 400 and "confirmation" in out["error"]
os.environ["PR_CHAIN_REQUEST_TIMEOUT"] = "0.1"
status, out = bd.lock_action(1580, {"action": "save"}, "maintainer")
assert status == 504 and "timed out" in out["error"]

# Stop confirms at the browser and records who acted before releasing both lock and claim.
(WORK / "claims/1580").mkdir(parents=True)
(WORK / "claims/1580/pid").write_text(str(os.getpid()))
(lock / "agent-pgid").write_text(str(os.getpid()))
killed = []
bd._kill_agent_processes = lambda pgid: killed.append(("group", pgid))
bd._kill_pid = lambda pid: killed.append(("owner", pid))
status, out = bd.lock_action(1580, {"action": "stop", "confirmed": True}, "maintainer")
assert status == 200 and out["saved"] == "stopped"
assert killed == [("group", str(os.getpid())), ("owner", str(os.getpid()))]
assert not lock.exists() and not (WORK / "claims/1580").exists()
row = json.loads((WORK / "ledger.jsonl").read_text().splitlines()[-1])
assert row["stage"] == "board-stop" and row["actor"] == "maintainer"

# Acknowledged save requests stop the run after the handoff is written.
lock.mkdir(parents=True)
(lock / "pid").write_text(str(os.getpid()))
(lock / "agent-pid").write_text(str(os.getpid()))
(lock / "agent-pgid").write_text(str(os.getpid()))
(WORK / "claims/1580").mkdir(parents=True)
os.environ["PR_CHAIN_REQUEST_TIMEOUT"] = "2"
def acknowledge():
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            request = json.loads((lock / "request.json").read_text())
            if request.get("action") == "save":
                ack_dir = lock / "acknowledgements"
                ack_dir.mkdir(exist_ok=True)
                (ack_dir / f"{request['id']}.json").write_text(json.dumps({"id": request["id"]}))
                return
        except (OSError, ValueError):
            time.sleep(.01)
threading.Thread(target=acknowledge, daemon=True).start()
status, out = bd.lock_action(1580, {"action": "save"}, "maintainer")
assert status == 200 and out["saved"] == "delivered"
assert not lock.exists() and not (WORK / "claims/1580").exists()
row = json.loads((WORK / "ledger.jsonl").read_text().splitlines()[-1])
assert row["stage"] == "board-save-stop"

# Missing and stale locks fail cleanly, and a save request can time out without claiming delivery.
status, out = bd.lock_action(1580, {"action": "message", "message": "hello"}, "maintainer")
assert status == 409 and "lock" in out["error"].lower()
shutil.rmtree(WORK, ignore_errors=True)
print("issue 72 board lock assertions passed")
