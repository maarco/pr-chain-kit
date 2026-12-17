#!/usr/bin/env python3
"""#388: a resume child stuck on one PR's fixer must not stop the other resume children.

Covers: the loop may start a second resume child while the first is busy (resume_slot); each resume child takes its own
lock key (command_lock_key); a lock another live process holds can be skipped at once (with_lock if_held); a second local
resume pass skips a batch fixer another pass is running; a shared pass moves past a PR another process holds (CLAIMED).
"""
import fixture_config  # noqa: E402,I001
import atexit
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
TMP = Path(tempfile.mkdtemp(prefix="resume-388-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


loop = load("prloop_388", ROOT / "bin/pr-chain-loop")
pc = load("prchain_388", ROOT / "bin/pr-chain")


class ResumeSlots(unittest.TestCase):
    def test_second_resume_child_starts_while_the_first_is_busy(self):
        now, live = 10_000.0, ["live"]
        no_backoff = lambda slot: 0
        self.assertEqual(loop.resume_slot({}, now - 200, now, no_backoff), "resume")
        self.assertEqual(loop.resume_slot({"resume": live}, now - 200, now, no_backoff), "resume2")
        self.assertIsNone(loop.resume_slot({"resume": live, "resume2": live}, now - 200, now, no_backoff))
        self.assertIsNone(loop.resume_slot({}, now - 10, now, no_backoff))  # one start per 180 s
        # a resume on cooldown is not dodged by the second slot: resume2 starts only while another child is busy
        self.assertIsNone(loop.resume_slot({}, now - 200, now, lambda s: now + 60 if s == "resume" else 0))
        self.assertIsNone(loop.resume_slot({"resume": live}, now - 200, now, lambda s: now + 60 if s == "resume2" else 0))


class ResumeLocks(unittest.TestCase):
    def test_each_resume_child_takes_its_own_lock_key(self):
        def key_for(pid, cmd="resume", pr=None):
            with patch.object(pc.os, "getpid", return_value=pid):
                return pc.command_lock_key(types.SimpleNamespace(cmd=cmd, pr=pr))

        self.assertNotEqual(key_for(111), key_for(222))
        self.assertEqual(key_for(0, cmd="run", pr=7), 7)
        self.assertEqual(key_for(0, cmd="issue", pr=7), "ops")

    def test_held_lock_is_skipped_without_exit(self):
        held = pc.LOCKS / "test-held-388"
        held.mkdir(parents=True, exist_ok=True)
        (held / "pid").write_text(str(os.getpid()))  # this process is alive, so the lock counts as held
        try:
            ran = []
            self.assertEqual(pc.with_lock(lambda: ran.append(1), key="test-held-388", if_held=[]), [])
            self.assertEqual(ran, [])
            with self.assertRaises(SystemExit):
                pc.with_lock(lambda: None, key="test-held-388")
        finally:
            shutil.rmtree(held, ignore_errors=True)


class LocalBatchPass(unittest.TestCase):
    def test_second_pass_skips_the_batch_fixer_another_pass_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            seed = work / "seed.md"
            seed.write_text("FAIL\n")
            (work / "batch.json").write_text(json.dumps({"fix": [{"pr": 1, "head": "h1", "seed": str(seed)}]}))
            state = work / "prs" / "1" / "STATE.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({"status": "BATCH-READY", "head": "h1", "gate_head": "h1"}))
            info = {"state": "OPEN", "headRefOid": "h1", "author": {"login": "owner"}}
            stop, entered, fixers = threading.Event(), threading.Event(), []

            def fixer(*args, **kwargs):
                fixers.append(args)
                entered.set()
                stop.wait(5)
                return "DONE"

            patches = [
                patch.object(pc, "WORK", work), patch.object(pc, "BATCH", work / "batch.json"),
                patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc.CFG, "land_mode", "batch"),
                patch.object(pc, "pr_info", return_value=info), patch.object(pc, "branch_head", return_value="h1"),
                patch.object(pc, "is_our_author", return_value=True), patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "held_label", return_value=False),
                patch.object(pc, "approval_withdrawn", return_value=None), patch.object(pc, "batch_plan"),
                patch.object(pc, "run_chain", side_effect=fixer), patch.object(pc, "log"),
            ]
            for item in patches:
                item.start()
            first = second = None
            try:
                first = threading.Thread(target=pc.resume_all, args=(types.SimpleNamespace(),), daemon=True)
                first.start()
                self.assertTrue(entered.wait(2), "the first pass never started its batch fixer")
                second = threading.Thread(target=pc.resume_all, args=(types.SimpleNamespace(),), daemon=True)
                second.start()
                second.join(2)
                self.assertFalse(second.is_alive(), "a second resume pass waited on the batch fixer another pass runs")
                self.assertEqual(len(fixers), 1, "a second resume pass started a second batch fixer")
            finally:
                stop.set()
                for thread in (first, second):
                    if thread is not None:
                        thread.join(2)
                for item in reversed(patches):
                    item.stop()


class SharedPass(unittest.TestCase):
    def test_shared_pass_moves_past_a_pr_another_process_holds(self):
        candidates = [(441, {"status": "WAITING-CI"}), (443, {"status": "AWAIT-HUMAN"})]
        seen = []

        def run(g, number, a, **kwargs):
            seen.append(number)
            return "CLAIMED" if number == 441 else "MERGED"  # 441: another live process holds its shared claim

        with patch.object(pc, "pr_state_files", return_value=[]), patch.object(pc, "STOPFILE", TMP / "no-stop"), \
                patch.object(pc, "log"), patch.object(pc.CFG, "land_mode", "pr"), \
                patch.object(pc.chain_engine.shared_steps, "init"), \
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=candidates), \
                patch.object(pc.chain_engine, "run", side_effect=run):
            results = pc.shared_resume_all(types.SimpleNamespace())
        self.assertEqual(seen, [441, 443])
        self.assertEqual(results, [(441, "CLAIMED"), (443, "MERGED")])


if __name__ == "__main__":
    unittest.main()
