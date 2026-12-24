"""A long fold of one PR does not hold up the fold of another; two folds of the same PR still take turns (#779)."""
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


def second_fold_overlaps(pc, first_pr, second_pr, wait):
    """Start a fold, hold it inside fold.py, start another; True when the second enters fold.py meanwhile."""
    first_entered, release_first, second_entered = threading.Event(), threading.Event(), threading.Event()

    def sh(*args, **_):
        if "fold.py" in str(args):
            if first_entered.is_set():
                second_entered.set()
            else:
                first_entered.set()
                assert release_first.wait(timeout=30), "first fold was not released"
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    pc.sh = sh
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        try:
            first = pool.submit(pc.fold_or_red, first_pr)
            assert first_entered.wait(timeout=30), "first fold did not start"
            second = pool.submit(pc.fold_or_red, second_pr)
            overlapped = second_entered.wait(timeout=wait)
        finally:
            release_first.set()
        first.result(timeout=30)
        second.result(timeout=30)
    assert second_entered.is_set(), "the second fold never ran"
    return overlapped


with tempfile.TemporaryDirectory(prefix="issue-779-folds-") as raw:
    tmp = pathlib.Path(raw)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"),
                      PR_CHAIN_WT_ROOT=str(tmp / "wt"))
    loader = importlib.machinery.SourceFileLoader("prchain_issue_779", str(ROOT / "bin/pr-chain"))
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

    assert not second_fold_overlaps(pc, 1, 1, wait=0.3), "two folds of one PR used its worktree at the same time"
    assert second_fold_overlaps(pc, 1, 2, wait=5), "the fold of PR 2 waited for the checks of PR 1"
print("issue 779 folds side by side: PASS")
