"""A GitHub rate limit while landing ends the run LIMITED, not LAND-STOPPED (#513).

land_pr.py prints RESULT: LIMITED until=<epoch> and exits with github.EX_LIMITED when GitHub pauses the account.
land() turned every non-zero exit into LAND-FAILED, so an approved, green pull request was parked as LAND-STOPPED
and woke only on a new push. land() must raise github.Limited instead, so resume lands it after the block."""
import fixture_config  # noqa: I001
import atexit
import importlib
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
tmp = pathlib.Path(tempfile.mkdtemp(prefix="land-limited--prc")).resolve()
atexit.register(shutil.rmtree, tmp, True)
github = importlib.import_module("github")
shared_landing = importlib.import_module("shared_landing")

env_os = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))}
os.environ.clear()
os.environ.update(env_os)
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"), PR_CHAIN_WT_ROOT=str(tmp / "wt"))
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)

head, until = "d" * 40, 1797594109
out = f"the merge bot did not merge within 4 min; merging directly\nRESULT: LIMITED until={until}\n"
ledger = []
pc.DRY = False
pc.pr_info = lambda pr, **kw: {"author": {"login": "owner"}}
pc.current_shared_owner = lambda: None
pc.batch_pr_reason = lambda pr: None
pc.ledger = lambda **kw: ledger.append(kw)


def helper(rc, stdout):
    return lambda *args, **kw: subprocess.CompletedProcess(args, rc, stdout, "")


with mock.patch.object(shared_landing, "worker_context", lambda *a: "{}"):
    pc.sh = helper(github.EX_LIMITED, out)
    try:
        result = pc.land(511, head, "rev")
    except github.Limited as lim:
        result = lim
    assert isinstance(result, github.Limited), f"a rate-limited landing must raise Limited, got {result!r}"
    assert int(result.until) == until, result.until
    assert ledger and ledger[-1]["stage"] == "land", ledger

    pc.sh = helper(1, "STOP: #511 is no longer ready to merge (BLOCKED, REVIEW_REQUIRED)\n")
    refused = pc.land(511, head, "rev")
    assert refused.startswith("LAND-FAILED: STOP: #511"), refused

print("all land rate limit checks passed")
