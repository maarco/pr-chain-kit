"""A board restart triggered from a worker thread must end in an exec of the new release, not a clean exit (#327).
Runs the real HTTP server and the real shutdown; only os.execv is replaced so the test process survives."""
import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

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
main_thread = threading.get_ident()
target = TMP / "releases" / "v9.9.9"


def fake_execv(exe, argv):
    calls.append((threading.get_ident(), argv))
    version = target.name.removeprefix("v")

    class ReleaseHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(version.encode("ascii"))

        def log_message(self, *args):
            pass

    replacement = HTTPServer(bd.BOARD_SERVER.server_address, ReleaseHandler)
    replacement_thread = threading.Thread(target=replacement.serve_forever, daemon=True)
    replacement_thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{replacement.server_port}/version") as response:
            assert response.read().decode("ascii") == version
    finally:
        replacement.shutdown()
        replacement.server_close()
        replacement_thread.join()


bd.os.execv = fake_execv
bd.BOARD_SERVER = bd.BoardHTTPServer(("127.0.0.1", 0), bd.H)
# The drain watcher runs on a daemon thread; the restart starts there, as in production.
threading.Thread(target=bd._trigger_board_restart, args=(target,), daemon=True).start()
serve_until_restart = getattr(bd, "_serve_until_restart", lambda server: server.serve_forever())
serve_until_restart(bd.BOARD_SERVER)  # returns only after the worker shut the server down
assert calls and pathlib.Path(calls[-1][1][2]).name == "pr-chain-board", (
    repr(calls[-1][1][2]), pathlib.Path(calls[-1][1][2]).name, calls
)
assert pathlib.Path(calls[-1][1][2]).parents[1].name == target.name, calls
assert calls[-1][0] == main_thread, "exec must run on the main thread after the old server closes"
print("board restart exec checks passed")
