"""A restarted controller resumes the live stage agent instead of starting it twice."""
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
TEST_CONFIG = ROOT / "chain/tests/test-config.toml"
CHECKS = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        CHECKS.append(name)


with tempfile.TemporaryDirectory(prefix="issue83-recovery-") as raw:
    root = pathlib.Path(raw)
    marker, starts, agent, controller = root / "agent.pid", root / "starts", root / "agent.sh", root / "controller.py"
    agent.write_text('#!/bin/sh\necho start >> "$ISSUE83_STARTS"\necho $$ > "$ISSUE83_MARKER"\nsleep 1\necho done\n')
    agent.chmod(0o755)
    controller.write_text('''import importlib.machinery, importlib.util, os, pathlib, sys
src = pathlib.Path(os.environ["ISSUE83_ROOT"]) / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("prchain_issue83", str(src))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue83", loader)); loader.exec_module(pc)
pc.agent_cmd = lambda *a, **k: [os.environ["ISSUE83_AGENT"]]
pc.run_agent("build", "codex:test", pathlib.Path("/dev/null"), pathlib.Path(os.environ["ISSUE83_DIR"]), pathlib.Path(os.environ["ISSUE83_DIR"]), "83")
''')
    env = dict(os.environ, HOME="/home/almazan/pr-chain/pr-chain-kit/work/scratch-home", ISSUE83_ROOT=str(ROOT),
               ISSUE83_DIR=str(root), ISSUE83_AGENT=str(agent), ISSUE83_MARKER=str(marker), ISSUE83_STARTS=str(starts),
               PR_CHAIN_CONFIG=str(TEST_CONFIG), KIT_WORK=str(root / "work"), PR_CHAIN_WT_ROOT=str(root / "wt"))
    first = subprocess.Popen([sys.executable, "-B", str(controller)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        if marker.exists() or first.poll() is not None:
            break
        time.sleep(0.01)
    check("first controller starts the stage agent", marker.exists(), True)
    if marker.exists():
        os.kill(first.pid, signal.SIGKILL)
        first.wait()
        second = subprocess.run([sys.executable, "-B", str(controller)], env=env, capture_output=True, text=True, timeout=10, check=False)
        check("restarted controller completes the existing agent", second.returncode, 0)
        check("recovery does not start a duplicate agent", starts.read_text().splitlines(), ["start"])
        record = root / "run.json"
        check("run record captures environment and agent session", record.exists(), True)
        if record.exists():
            saved = json.loads(record.read_text())
            check("run record has checkout and template identity", bool(saved.get("checkout")) and bool(saved.get("template_version")), True)
            check("run record has agent session", bool(saved.get("agent_session")), True)
    else:
        first.terminate()
        first.wait()

if CHECKS:
    raise SystemExit(1)
