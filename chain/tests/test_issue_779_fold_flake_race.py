"""Concurrent folds reuse one issue for a flaky merge check."""
import fixture_config  # noqa: I001
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import threading
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory() as raw:
    tmp = pathlib.Path(raw)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"),
                      PR_CHAIN_WT_ROOT=str(tmp / "wt"))
    loader = importlib.machinery.SourceFileLoader("fold_flake_race", str(ROOT / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.DRY, pc.FOLD_LOCKS = False, tmp / "locks"
    pc.fold_worktree, pc.heal_train = lambda pr: tmp / f"train-{pr}", lambda _: None
    pc.fetch, pc.branch_head, pc.needs_main = lambda _: "base", lambda _: "head", lambda *_: True
    pc.pr_info = lambda _: {"isCrossRepository": False, "headRefOid": "head"}
    pc.ledger, pc.log, pc.fold_timeout = lambda **_: None, lambda *_: None, lambda: 10
    output = "\n".join((
        json.dumps({"stage": "fold-flake", "test": "tests/shared.py", "first": "failed", "retry": "passed"}),
        json.dumps({"pr": "1", "branch": "b", "old": "o", "base": "m", "new": "n"}),
    ))
    folds, lists = threading.Barrier(2), threading.Barrier(2)
    state_lock, issues, creates = threading.Lock(), [], []

    def gh_json(*_):
        with state_lock:
            snapshot = list(issues)
        try:
            lists.wait(timeout=0.7)
        except threading.BrokenBarrierError:
            pass
        return snapshot

    def sh(*args, **_):
        if "fold.py" in str(args):
            try:
                folds.wait(timeout=0.7)
            except threading.BrokenBarrierError:
                pass
            return types.SimpleNamespace(returncode=0, stdout=output, stderr="")
        if "create" in args:
            title = args[args.index("--title") + 1]
            with state_lock:
                creates.append(title)
                issues.append({"number": len(issues) + 1, "title": title})
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    pc.gh_json, pc.sh = gh_json, sh
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(pc.fold, pr, {"isCrossRepository": False, "headRefOid": "head"}) for pr in (1, 2)]
        [result.result(timeout=120) for result in results]
    assert len(creates) == 1, f"expected 1 flake issue create(s), observed {len(creates)}"
print("concurrent fold flake issue reuse: PASS")
