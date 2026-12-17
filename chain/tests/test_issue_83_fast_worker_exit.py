"""A completed fast worker remains reusable when its process marker is already gone."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue83-fast-exit-") as raw:
    tmp = Path(raw)
    (tmp / "work").mkdir()
    agent = tmp / "agent.sh"
    starts = tmp / "starts"
    agent.write_text(f"#!/bin/sh\necho run >> {starts}\nexit 0\n")
    agent.chmod(0o755)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(),
                      KIT_WORK=str(tmp / "work"), PR_CHAIN_WT_ROOT=str(tmp / "wt"))
    loader = importlib.machinery.SourceFileLoader("pc_issue83_fast_exit", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.CFG.recover_runs = True
    pc.agent_cmd = lambda *a, **kw: [str(agent)]
    original_started = pc.recovery.started
    original_popen = pc.subprocess.Popen
    children = []

    def tracked_popen(*args, **kwargs):
        child = original_popen(*args, **kwargs)
        children.append(child)
        return child

    pc.subprocess.Popen = tracked_popen

    def delayed_started(outdir, record, pid):
        children[-1].wait()
        original_started(outdir, record, pid)

    pc.recovery.started = delayed_started
    first = pc.run_agent("build", "codex:test", tmp, tmp, tmp, "83")
    record = json.loads((tmp / "run.json").read_text())
    assert first["rc"] == 0, first
    assert record["status"] == "complete", record
    assert record["agent_session"]["start"] == "unavailable", record
    pc.run_agent("build", "codex:test", tmp, tmp, tmp, "83")
    launches = starts.read_text().splitlines()
    assert launches == ["run"], f"completed stage relaunched: {launches}"
print("issue 83 fast worker recovery: PASS")
