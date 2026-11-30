"""A controller crash immediately after Popen must not start a second stage agent."""
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix="issue83-spawn-window-") as raw:
    root = pathlib.Path(raw)
    agent = root / "agent.sh"
    agent.write_text('#!/bin/sh\necho start >> "$STARTS"\nsleep 3\necho \'{"type":"result"}\'\n')
    agent.chmod(0o755)
    controller = root / "controller.py"
    controller.write_text('''import importlib.machinery, importlib.util, os, pathlib, time
src = pathlib.Path(os.environ["ROOT"]) / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("pc", str(src)); pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc", loader)); loader.exec_module(pc)
pc.CFG.recover_runs = True
pc.agent_cmd = lambda *a, **k: [os.environ["AGENT"]]
if os.environ.get("PAUSE_AFTER_SPAWN"):
    def paused(outdir, record, pid):
        pathlib.Path(os.environ["READY"]).write_text(str(pid)); time.sleep(10)
    pc.recovery.started = paused
pc.run_agent("build", "codex:test", pathlib.Path("/dev/null"), pathlib.Path(os.environ["DIR"]), pathlib.Path(os.environ["DIR"]), "83")
''')
    env = dict(os.environ, HOME="/home/almazan/pr-chain/pr-chain-kit/work/scratch-home", ROOT=str(ROOT),
               DIR=str(root), AGENT=str(agent), STARTS=str(root / "starts"), READY=str(root / "ready"),
               PAUSE_AFTER_SPAWN="1", PR_CHAIN_CONFIG=str(ROOT / "chain/tests/test-config.toml"),
               KIT_WORK=str(root / "work"), PR_CHAIN_WT_ROOT=str(root / "wt"))
    (root / "work").mkdir()
    first = subprocess.Popen([sys.executable, "-B", str(controller)], env=env)
    for _ in range(500):
        if (root / "ready").exists():
            break
        time.sleep(0.01)
    assert (root / "ready").exists(), "controller never reached the post-spawn/pre-record window"
    os.kill(first.pid, signal.SIGKILL)
    first.wait()
    env.pop("PAUSE_AFTER_SPAWN")
    second = subprocess.run([sys.executable, "-B", str(controller)], env=env, timeout=10, check=False)
    assert second.returncode == 0
    assert (root / "starts").read_text().splitlines() == ["start"]
