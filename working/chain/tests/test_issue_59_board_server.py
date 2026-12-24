"""The board server must not wait on a DNS hostname lookup."""
import fixture_config  # noqa: E402,I001
import http.server
import importlib.machinery
import importlib.util
import os
import pathlib
import socket
import tempfile
import threading
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="board-server--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(bd)
bd.WORK = WORK

original_getfqdn = socket.getfqdn
calls = []


def slow_getfqdn(host):
    calls.append(host)
    time.sleep(2)
    return host


socket.getfqdn = slow_getfqdn
try:
    # Fall back to the old production class on the base revision so the test
    # reproduces its hostname lookup rather than failing on a missing symbol.
    server_class = getattr(bd, "BoardHTTPServer", http.server.ThreadingHTTPServer)
    started = time.monotonic()
    server = server_class(("127.0.0.1", 0), bd.H)
    elapsed = time.monotonic() - started
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/", timeout=3) as response:
            assert response.status == 200
        assert calls == [], f"socket.getfqdn was called for {calls!r}"
        assert elapsed < 1.5, f"server construction took {elapsed:.2f}s"
    finally:
        server.shutdown()
        server.server_close()
finally:
    socket.getfqdn = original_getfqdn
