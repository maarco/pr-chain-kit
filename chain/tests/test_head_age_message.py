"""A fresh-head wait reason reports the configured age in pr-chain's pick output."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = tempfile.mkdtemp(prefix="headage--prc")
loader = importlib.machinery.SourceFileLoader("prchain", str(ROOT / "bin/pr-chain"))
sys_module = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(sys_module)

sys_module.LIM["head_min_age_minutes"] = 17
sys_module.gh_json = lambda *args, **kwargs: {
    "commit": {"committer": {"date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}}
}
sys_module.chain_pushed = lambda _head: False
pr = {"number": 106, "headRefOid": "fresh-head", "author": {"login": "owner"}}
reason = sys_module.owner_reason(pr, "")
assert reason == "head pushed less than 17 min ago", reason

sys_module.STOPFILE = pathlib.Path(tempfile.mkdtemp()) / "STOP"
sys_module.DRY = True
sys_module.claim = lambda _pr: True
sys_module.pr_info = lambda _pr: {"state": "OPEN", "author": {"login": "owner"}, "files": []}
sys_module.branch_head = lambda _info: "head"
sys_module.fold_or_red = lambda _pr: "head"
captured = []
sys_module.die = lambda _pr, status, why: captured.append((status, why)) or status
args = types.SimpleNamespace(max_rounds=0, vision_ok=False, no_gate=False, no_post=True,
                             no_human=False, land=True, max_audits=2, max_ui=3)
sys_module._run_chain_py(106, args)
assert captured[0][0] == "RESTING", captured
assert "round cap" in captured[0][1], captured[0][1]
assert "17 min old" in captured[0][1], captured[0][1]
print("PASS")
