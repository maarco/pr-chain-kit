"""Each PR fold has isolated state while host-resource checks run one at a time."""
import concurrent.futures
import fcntl
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue-137-fold--"))
config = ROOT / "chain/tests/test-config/config.json"
os.environ["PR_CHAIN_CONFIG"] = str(config)
os.environ["KIT_WORK"] = str(tmp / "work")
(tmp / "work").mkdir()
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
loader = importlib.machinery.SourceFileLoader("prchain_issue_137", str(ROOT / "bin/pr-chain"))
spec = importlib.util.spec_from_loader(loader.name, loader)
pc = importlib.util.module_from_spec(spec)
loader.exec_module(pc)

pc.kit = types.SimpleNamespace(TRAIN=tmp / "fold")
locks = []
fold_envs = []

def sh(*cmd, **kwargs):
    if any("fold.py" in str(arg) for arg in cmd):
        fold_envs.append(kwargs.get("env", {}).get("KIT_TRAIN"))
    return types.SimpleNamespace(returncode=0, stdout="", stderr="")

pc.sh = sh
pc.fetch = lambda info: "main"
pc.branch_head = lambda info: "head"
pc.needs_main = lambda head, main: True
pc.contains_main = lambda head, main: False
pc.ledger = lambda **kwargs: None
pc.log = lambda message: None
pc.pr_info = lambda pr: {"headRefOid": "head"}

# Replace flock only to observe the host and PR lock files; the test has no competing processes.
real_flock = fcntl.flock

def observe_flock(fd, operation):
    if operation == fcntl.LOCK_EX:
        locks.append(pathlib.Path(fd.name))
    return real_flock(fd, operation)

fcntl.flock = observe_flock
try:
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(pc.fold, pr, {"isCrossRepository": False, "headRefOid": "head"})
                   for pr in (137, 138)]
        [future.result(timeout=15) for future in results]
finally:
    fcntl.flock = real_flock

assert len(set(fold_envs)) == 2, f"different PRs used the same fold worktree: {fold_envs}"
assert len({lock for lock in locks if lock.name.endswith(".lock") and lock.name != "resource.lock"}) == 2, locks
assert locks.count(pc.FOLD_LOCKS / "resource.lock") == 2, f"folds did not share the host resource lock: {locks}"
# A dirty worktree is discarded and re-added before the next fold.
train = pc.fold_worktree(139)
train.mkdir(parents=True)
(train / "leftover").write_text("dirty")
recovery = []
def recover_sh(*cmd, **kwargs):
    recovery.append(cmd)
    if cmd[:4] == ("git", "-C", str(train), "status"):
        return types.SimpleNamespace(returncode=0, stdout="?? leftover\n", stderr="")
    return types.SimpleNamespace(returncode=0, stdout="", stderr="")
pc.sh = recover_sh
pc.heal_train(train)
assert not train.exists(), "dirty fold worktree was not removed before rebuilding"
assert any(cmd[:4] == ("git", "-C", str(pc.CHECKOUT), "worktree") and "add" in cmd for cmd in recovery), recovery
print("PASS: folds use distinct worktrees and a shared resource lock; dirty worktree recovery is isolated")
