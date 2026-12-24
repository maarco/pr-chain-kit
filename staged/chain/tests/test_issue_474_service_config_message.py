"""The board reports the converted legacy configuration path on service startup (#474)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOARD_IMPORT = """import importlib.machinery, importlib.util, sys
sys.argv[0] = sys.argv[1]
loader = importlib.machinery.SourceFileLoader('board_probe', sys.argv[0])
spec = importlib.util.spec_from_loader(loader.name, loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)
"""


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        old_work = home / "old-work"
        old_work.mkdir()
        (old_work / "STOP").touch()
        old = home / "pr-chain.toml"
        old.write_text(f'[repo]\nslug = "fixture/example"\n[paths]\nwork = "{old_work}"\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "XDG_"))}
        env.update(HOME=tmp, PR_CHAIN_CONFIG=str(old))
        loop = subprocess.run([sys.executable, "-B", str(ROOT / "bin/pr-chain-loop")], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=30, check=False)
        assert loop.returncode == 0, loop.stderr
        assert "configuration now lives" in loop.stderr, loop.stderr
        board = subprocess.run([sys.executable, "-B", "-c", BOARD_IMPORT,
                                str(ROOT / "bin/pr-chain-board")], cwd=ROOT, env=env,
                               capture_output=True, text=True, timeout=30, check=False)
        assert board.returncode == 0, board.stderr
        assert "configuration now lives" in board.stderr, board.stderr
    print("loop and board report the converted configuration path: ok")


if __name__ == "__main__":
    main()
