"""Concurrent resume continuations keep their verified shared owner in context."""
import fixture_config  # noqa: I001

import atexit
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import shutil
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="resume-owner-483-"))
WORK = TMP / "work"
atexit.register(shutil.rmtree, TMP, True)
BOARD_CONFIG = WORK / "board-config.json"
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")
os.environ["PR_CHAIN_BOARD_CONFIG"] = str(BOARD_CONFIG)


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


pc = load("prchain_owner_483", ROOT / "bin/pr-chain")


class ResumeOwnerContext(unittest.TestCase):
    def test_parallel_owners_keep_their_active_worktree(self):
        first_set, second_set = threading.Event(), threading.Event()

        def observe(number, ready, other):
            owner = types.SimpleNamespace(generation=f"g{number}")
            pc.set_shared_owner(owner)
            path = TMP / f"worktree-{number}"
            pc._set_shared_active_worker(path, number)
            ready.set()
            self.assertTrue(other.wait(120), "the other continuation did not publish its worktree")
            return pc.shared_active_worker()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(observe, 441, first_set, second_set)
            second = workers.submit(observe, 443, second_set, first_set)
            self.assertEqual(first.result(timeout=120), ((TMP / "worktree-441").resolve(), 441))
            self.assertEqual(second.result(timeout=120), ((TMP / "worktree-443").resolve(), 443))

    def test_parallel_activations_keep_their_own_shared_owner(self):
        WORK.mkdir(parents=True, exist_ok=True)
        BOARD_CONFIG.write_text(json.dumps({"threads": 2}), encoding="utf-8")
        candidates = [(441, {"status": "WAITING-CI"}), (443, {"status": "WAITING-CI"})]
        first_set, second_set = threading.Event(), threading.Event()
        observed = []
        shared = pc.chain_engine.shared_steps

        def run(_globals, number, _args, **_kwargs):
            resource = types.SimpleNamespace(number=number)
            snapshot = types.SimpleNamespace(record=types.SimpleNamespace(resource=resource))
            ctx = types.SimpleNamespace(
                shared=types.SimpleNamespace(owner=None, verified=False, issue_number=None, pr_number=None),
                pc=pc,
                pr=number,
            )
            shared._activate(ctx, "pr", number, snapshot)
            if number == 441:
                first_set.set()
                self.assertTrue(second_set.wait(120), "second continuation did not activate its owner")
                observed.append((ctx.shared.owner, pc.current_shared_owner()))
            else:
                self.assertTrue(first_set.wait(120), "first continuation did not activate its owner")
                second_set.set()
            return "MERGED"

        patches = [
            patch.object(pc, "pr_state_files", return_value=[]),
            patch.object(pc, "STOPFILE", TMP / "no-stop"),
            patch.object(pc, "log"),
            patch.object(pc.CFG, "land_mode", "pr"),
            patch.object(shared, "init"),
            patch.object(shared, "_authority", return_value=object()),
            patch.object(shared, "_publisher", return_value=object()),
            patch.object(shared, "_generation", side_effect=lambda snapshot: f"g{snapshot.record.resource.number}"),
            patch.object(shared, "_record_value", side_effect=lambda _snapshot, _key: "run"),
            patch.object(shared, "_start_supervisor"),
            patch.object(shared, "remote_resume_candidates", return_value=candidates),
            patch.object(pc.chain_engine, "run", side_effect=run),
        ]
        for item in patches:
            item.start()
        try:
            pc.shared_resume_all(types.SimpleNamespace())
        finally:
            pc.set_shared_owner(None)
            for item in reversed(patches):
                item.stop()
        self.assertEqual(
            observed[0][0].number,
            observed[0][1].number,
            "the first continuation observed the second PR shared owner",
        )

    def test_operation_scope_is_per_thread(self):
        first_set, second_set = threading.Event(), threading.Event()

        def observe(scope, ready, other):
            pc.set_shared_operation_scope(scope)
            ready.set()
            self.assertTrue(other.wait(120), "the other operation did not set its scope")
            return pc.current_shared_operation_scope()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(observe, "WAITING-CI:441", first_set, second_set)
            second = workers.submit(observe, "WAITING-CI:443", second_set, first_set)
            self.assertEqual(first.result(timeout=120), "WAITING-CI:441")
            self.assertEqual(second.result(timeout=120), "WAITING-CI:443")

    def test_resume_pool_thread_starts_each_continuation_clean(self):
        WORK.mkdir(parents=True, exist_ok=True)
        BOARD_CONFIG.write_text(json.dumps({"threads": 1}), encoding="utf-8")  # one pool thread runs both, in order
        candidates = [(441, {"status": "WAITING-CI"}), (443, {"status": "WAITING-CI"})]
        entry = {}

        def run(_globals, number, _args, **_kwargs):
            entry[number] = (pc.current_shared_owner(), pc.current_shared_operation_scope())
            pc.set_shared_owner(types.SimpleNamespace(generation=f"g{number}"))
            pc.set_shared_operation_scope(f"WAITING-CI:{number}")
            return "MERGED"

        patches = [
            patch.object(pc, "pr_state_files", return_value=[]),
            patch.object(pc, "STOPFILE", TMP / "no-stop"),
            patch.object(pc, "log"),
            patch.object(pc.CFG, "land_mode", "pr"),
            patch.object(pc.chain_engine.shared_steps, "init"),
            patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=candidates),
            patch.object(pc.chain_engine, "run", side_effect=run),
        ]
        for item in patches:
            item.start()
        try:
            pc.shared_resume_all(types.SimpleNamespace())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(entry[441], (None, pc.SHARED_OPERATION_SCOPE))
        self.assertEqual(
            entry[443], (None, pc.SHARED_OPERATION_SCOPE),
            "the second continuation on the pool thread inherited the first one's owner or scope",
        )

    def test_module_owner_applies_after_a_thread_clears_its_own(self):
        module_owner = types.SimpleNamespace(generation="module")
        seen = []

        def run():
            pc.set_shared_owner(types.SimpleNamespace(generation="thread"))
            pc.set_shared_owner(None)
            pc.SHARED_OWNER = module_owner
            seen.append(pc.current_shared_owner())

        with patch.object(pc, "SHARED_OWNER", None):
            worker = threading.Thread(target=run)
            worker.start()
            worker.join(120)
        self.assertEqual(seen, [module_owner], "a thread that cleared its owner hid the module owner set after it")

    def test_engine_exception_releases_the_owner_supervisor(self):
        WORK.mkdir(parents=True, exist_ok=True)
        BOARD_CONFIG.write_text(json.dumps({"threads": 1}), encoding="utf-8")

        class FakeSupervisor:
            def __init__(self):
                self.releases = 0

            def release(self):
                self.releases += 1

        supervisor = FakeSupervisor()
        owner = types.SimpleNamespace(generation="g441", stopped=False, supervisor=supervisor)
        nodes = {"claim": {"do": "claim", "next": {}}}
        logged = []
        shared = pc.chain_engine.shared_steps

        def run(_globals, number, _args, **_kwargs):
            pc.set_shared_owner(owner)
            ctx = types.SimpleNamespace(
                pc=pc, pr=number, limits={}, counts={}, node=None, shared=types.SimpleNamespace(owner=owner),
            )
            # before_node runs outside the engine's handler try, so its exception leaves the owner installed on this thread.
            return pc.chain_engine._run_nodes(
                ctx, None, "claim", nodes, {}, types.SimpleNamespace(update=lambda *_: None),
            )

        patches = [
            patch.object(pc, "pr_state_files", return_value=[]),
            patch.object(pc, "STOPFILE", TMP / "no-stop"),
            patch.object(pc, "log", side_effect=lambda message, *_args, **_kwargs: logged.append(message)),
            patch.object(pc.CFG, "land_mode", "pr"),
            patch.object(shared, "init"),
            patch.object(shared, "remote_resume_candidates", return_value=[(441, {"status": "WAITING-CI"})]),
            patch.object(shared, "before_node", side_effect=RuntimeError("before_node failed")),
            patch.object(pc.chain_engine, "run", side_effect=run),
        ]
        for item in patches:
            item.start()
        try:
            results = pc.shared_resume_all(types.SimpleNamespace())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(results, [(441, "RECOVERY-RETRY")], "the engine exception did not reach the resume continuation")
        self.assertTrue(any("before_node failed" in message for message in logged), logged)
        self.assertEqual(supervisor.releases, 1, "the failed continuation left its supervisor heartbeating the claim")
        self.assertTrue(owner.stopped)


if __name__ == "__main__":
    unittest.main()
