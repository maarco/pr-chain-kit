"""A fresh-head wait reason reports the configured age."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import time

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
print("PASS")
