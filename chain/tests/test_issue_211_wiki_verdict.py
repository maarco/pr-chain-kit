"""The board wiki describes the verdicts UI reviewers can actually return."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = tempfile.mkdtemp(prefix="wiki-verdict-")
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)
server = board.BoardHTTPServer(("127.0.0.1", 0), board.H)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    with urlopen(f"http://127.0.0.1:{server.server_port}/wiki") as response:
        page = response.read().decode()
    description = re.search(r"ui:\{t:'UI Review'.*?d:'([^']*)'", page, re.DOTALL).group(1)
    assert "PASS, FAIL or STACK-BROKEN" in description, description
    assert "NOT-SHOWN" not in description, description
finally:
    server.shutdown()
    server.server_close()
    thread.join()
print("PASS: UI Review wiki verdict list")
