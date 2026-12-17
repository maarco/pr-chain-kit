"""Agents use a worktree-local temp folder that is removed with their stage worktree."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
from unittest import mock

root = pathlib.Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
scratch = pathlib.Path(tempfile.mkdtemp(prefix="issue-61--prc")).resolve()
atexit.register(shutil.rmtree, scratch, True)
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(scratch / "work"),
                  PR_CHAIN_WT_ROOT=str(scratch / "wt"))
sys.path.insert(0, str(root / "chain"))
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)
__import__("gh_legacy").offline()  # no test reaches the real gh (#353)
pc.WORK.mkdir(parents=True, exist_ok=True)

stage = pc.WT_ROOT / "pr-61-r1-fix"
stage.mkdir(parents=True)
outdir = scratch / "round"
pc.runner = lambda model: ("stub", "stub")
pc.agent_cmd = lambda model, prompt, brief=None: [
    sys.executable, "-c",
    (
        "import json,os,tempfile; print(json.dumps({'tmpdir':os.getenv('TMPDIR'),'tmp':os.getenv('TMP'),"
        "'temp':os.getenv('TEMP'),'actual':tempfile.gettempdir()}))"
    ),
]

result = pc.run_agent("fix", None, scratch / "brief.md", stage, outdir, 61)
assert result["rc"] == 0, result
child = json.loads((outdir / "out.jsonl").read_text().splitlines()[0])
expected = stage.with_name(stage.name + ".tmp")
assert child["tmpdir"] == str(expected), child
assert child["tmp"] == str(expected) and child["temp"] == str(expected), child
assert child["actual"] == str(expected), child
assert expected.is_dir(), f"stage temp folder was not created: {expected}"
command = pc.sh(sys.executable, "-c",
                ("import json,os,tempfile; print(json.dumps([os.getenv('TMPDIR'),os.getenv('TMP'),"
                 "os.getenv('TEMP'),tempfile.gettempdir()]))"), cwd=stage)
assert json.loads(command.stdout) == [str(expected)] * 4, command.stdout

pc.stop_procs_in = lambda path: []
pc.sh = lambda *args, **kwargs: __import__("subprocess").CompletedProcess(args, 0, "", "")
pc.drop_wt(stage)
assert not expected.exists(), f"stage temp folder survived worktree cleanup: {expected}"

usage = type(shutil.disk_usage(scratch))(1000, 900, 100)
with mock.patch.object(pc.shutil, "disk_usage", return_value=usage), \
     mock.patch.object(pc, "gh_json", return_value={}), \
     mock.patch.object(pc, "loop_alive", return_value=True), \
     mock.patch.object(pc, "run_janitor"):
    rows = pc.doctor()
assert any(row["kind"] == "system-temp-high" and "90%" in row["what"] for row in rows), rows
print("PASS")
