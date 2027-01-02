"""Board writes reject untrusted Host headers before reading request bodies."""
import http.client
import importlib.machinery
import importlib.util
import json
import os
import threading
from pathlib import Path

import fixture_config  # noqa: E402,I001

ROOT = Path(__file__).resolve().parents[2]
settings = json.loads(Path(fixture_config.__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
settings["board"] = {"allowed_hosts": ["board.example:8443"]}
os.environ["PR_CHAIN_CONFIG"] = fixture_config.make(settings)
loader = importlib.machinery.SourceFileLoader("board_193", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(board)

board.start_loop = lambda: (True, "started")
server = board.BoardHTTPServer(("127.0.0.1", 0), board.H)
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_port


def post(host, origin=None, path="/api/loop", send_body=True, extra_headers=()):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    conn.putrequest("POST", path, skip_host=True)
    if host is not None:
        conn.putheader("Host", host)
    for name, value in extra_headers:
        conn.putheader(name, value)
    if origin is not None:
        conn.putheader("Origin", origin)
    conn.putheader("Content-Type", "application/json")
    body = b'{"action":"start"}'
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body if send_body else None)
    response = conn.getresponse()
    status = response.status
    response.read()
    conn.close()
    return status


try:
    attacker = f"attacker.example:{port}"
    assert post(attacker, f"http://{attacker}") == 403, "same-origin unlisted Host accepted"
    for path in ("/api/config", "/api/loop", "/api/pr/1/approve", "/api/pr/1/runs", "/api/updates/check"):
        assert post(attacker, f"http://{attacker}", path, send_body=False) == 403
    loopback = f"127.0.0.1:{port}"
    assert post(loopback, f"http://{loopback}") == 200
    assert post("board.example:8443", "https://board.example:8443") == 200
    assert post(loopback, "http://attacker.example") == 403
    assert post(None) == 403
    assert post(loopback, extra_headers=(("Host", attacker),)) == 403
    assert post(f"127.0.0.1:{port + 1}") == 403
    print("board host validation: ok")
finally:
    server.shutdown()
    server.server_close()
