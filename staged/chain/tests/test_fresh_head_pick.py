"""A recent human push becomes eligible after the short head-age wait."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = tempfile.mkdtemp(prefix="freshhead--prc")
loader = importlib.machinery.SourceFileLoader("prchain", str(ROOT / "bin/pr-chain"))
sys_module = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(sys_module)

pushed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 6 * 60))
sys_module.gh_cached = lambda *args, **kwargs: {"commit": {"committer": {"date": pushed_at}}}
sys_module.chain_pushed = lambda _head: False
pr = {
    "number": 645,
    "headRefOid": "recent-head",
    "author": {"login": "owner"},
    "baseRefName": sys_module.CFG.branch,
    "files": [],
    "additions": 0,
    "deletions": 0,
    "labels": [],
    "mergeStateStatus": "CLEAN",
}
row = sys_module.rank([pr], prios={})[0]
assert row["owner"] is None, row["owner"]
print("PASS: six-minute-old push is free for the picker")
