"""Resource-heavy merge checks are serialized across distinct PRs."""
import fixture_config  # noqa: E402,I001
import concurrent.futures
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import threading
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue-145-fold-lock-") as raw:
    tmp = pathlib.Path(raw)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"),
                      PR_CHAIN_WT_ROOT=str(tmp / "wt"))
    loader = importlib.machinery.SourceFileLoader("prchain_issue_145_concurrency", str(ROOT / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.DRY = False
    pc.FOLD_LOCKS = tmp / "locks"
    pc.fold_worktree = lambda pr: tmp / f"train-{pr}"
    pc.heal_train = lambda _: None
    pc.pr_info = lambda _: {"isCrossRepository": False}
    pc.fetch = lambda _: "base"
    pc.branch_head = lambda _: "head"
    pc.needs_main = lambda *_: True
    pc.ledger = lambda **_: None
    pc.log = lambda *_: None
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()
    calls = [0]

    def sh(*args, **kwargs):
        if "fold.py" in str(args):
            calls[0] += 1
            if calls[0] == 1:
                first_entered.set()
                assert release_first.wait(timeout=5), "first fold was not released"
            else:
                second_entered.set()
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    pc.sh = sh
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(pc.fold_or_red, 1)
        assert first_entered.wait(timeout=5), "first fold did not start"
        second = pool.submit(pc.fold_or_red, 2)
        overlapped = second_entered.wait(timeout=0.3)
        release_first.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert not overlapped, "two distinct PR folds entered the expensive fold check concurrently"
print("issue 145 fold concurrency: PASS")
