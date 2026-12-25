#!/usr/bin/env python3
"""Resolve another process's configuration in its own home and working directory."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("loop_foreign_paths", str(root / "bin/pr-chain-loop"))
loop = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(loop)

if Path("/proc/self/environ").exists():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        (base / "bin").mkdir()
        (base / "bin/pr-chain").write_text("import time\ntime.sleep(30)\n")
        home = base / "home"
        for folder, slug in ((home / ".config/pr-chain/config", "home/repo"), (base / "xdg/pr-chain/config", "xdg/repo")):
            folder.mkdir(parents=True)
            (folder / "config.json").write_text('{"schema_version": 1, "files": {"settings": "settings.json"}}\n')
            (folder / "settings.json").write_text('{"repo": {"slug": "%s"}}\n' % slug)
        for env, expected in (
            ({"HOME": str(home), "PR_CHAIN_CONFIG": "~/.config/pr-chain/config/config.json"}, "home/repo"),
            ({"HOME": str(home), "XDG_CONFIG_HOME": "xdg"}, "xdg/repo"),
            ({"HOME": str(home), "PR_CHAIN_CONFIG": "~/.config/pr-chain/pr-chain.toml"}, "home/repo"),
        ):
            proc = subprocess.Popen([sys.executable, "bin/pr-chain", "run", "6"], cwd=base, env=env)
            try:
                time.sleep(0.1)
                assert loop.process_repo(proc.pid) == expected
            finally:
                proc.terminate()
                proc.wait()
print("loop foreign config path checks passed")
