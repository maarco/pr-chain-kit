"""A board restart triggered from a worker thread must end in an exec of the new release, not a clean exit (#327).
Runs the real HTTP server and the real shutdown; only os.execv is replaced so the test process survives."""
import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile
import threading

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="board-restart-")).resolve()
(TMP / "work").mkdir()
cfg = TMP / "pr-chain.toml"
cfg.write_text('[repo]\nslug = "org/app"\n', encoding="utf-8")
cfg.chmod(0o600)
os.environ["PR_CHAIN_CONFIG"] = str(cfg)
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board_327", str(ROOT / "bin" / "pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_327", loader))
loader.exec_module(bd)

calls = []
bd.os.execv = lambda exe, argv: calls.append(argv)
bd.time.sleep = lambda s: None
bd.BOARD_SERVER = bd.BoardHTTPServer(("127.0.0.1", 0), bd.H)
target = TMP / "releases" / "v9.9.9"
# The drain watcher runs on a daemon thread; the restart starts there, as in production.
threading.Thread(target=bd._trigger_board_restart, args=(target,), daemon=True).start()
bd._serve_until_restart(bd.BOARD_SERVER)  # returns only after the worker shut the server down
assert calls and calls[-1][2] == str(target / "bin" / "pr-chain-board"), calls
print("board restart exec checks passed")
