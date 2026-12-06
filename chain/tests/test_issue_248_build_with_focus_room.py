"""auto builds an issue while the focus set has room; it waits only when the set is full (#248). Stubs only (no gh, no agents)."""
import atexit
import importlib.machinery
import importlib.util
import math
import os
import pathlib
import shutil
import sys
import tempfile

tmp = pathlib.Path(tempfile.mkdtemp(prefix="i248--prc"))
atexit.register(shutil.rmtree, tmp, True)
root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = str(root / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
src = root / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("prchain", str(src))
sys.dont_write_bytecode = True
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader)); loader.exec_module(pc)
fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok: fails.append(name)

pc.LIM["prs_at_once"] = 12
check("8 of 12 in flight: building may go", pc.focus_full([1, 2, 3, 4, 5, 6, 7, 8]), False)
check("12 of 12 in flight: building waits", pc.focus_full(list(range(12))), True)
check("nothing in flight: building may go", pc.focus_full([]), False)
pc.LIM["prs_at_once"] = 1
check("prs_at_once 1, one in flight: unchanged, building waits", pc.focus_full([7]), True)
pc.LIM["prs_at_once"] = math.inf
check("no limit: building may go", pc.focus_full(list(range(40))), False)
check("auto asks focus_full before skipping a build", "if focus_full(cmd_pick.focus):" in src.read_text(), True)
if fails:
    raise SystemExit(f"{len(fails)} failed: {fails}")
print("issue 248 build with focus room: PASS")
