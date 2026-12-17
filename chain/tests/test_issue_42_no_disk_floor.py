"""Issue #42: issue builds proceed even when the temp volume reports no free bytes."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="issue42-no-disk-floor--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "import-work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "import-wt")
os.environ["PR_CHAIN_" + "DISK_" + "FLOOR_GB"] = "1000000"
loader = importlib.machinery.SourceFileLoader("prchain_issue42", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue42", loader))
loader.exec_module(pc)

pc.WORK.mkdir(parents=True, exist_ok=True)
real_disk_usage = pc.shutil.disk_usage
pc.shutil.disk_usage = lambda path: shutil._ntuple_diskusage(total=1, used=1, free=0)
pc.gh_json = lambda *args: []  # no GitHub or network; stop at the normal claim boundary
pc.claim = lambda key: False
try:
    result = pc.build_issue(42, None)
finally:
    pc.shutil.disk_usage = real_disk_usage
    shutil.rmtree(TMP, ignore_errors=True)

assert not str(result).startswith("skipped: only "), result
assert result == "CLAIMED", result
print("PASS: zero free bytes do not stop issue building")
