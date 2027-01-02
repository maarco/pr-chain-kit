"""Two concurrent resume passes share the configured continuation limit."""
import fixture_config  # noqa: I001

import atexit
import errno
import importlib.machinery
import importlib.util
import json
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="resume-cap-483-"))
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


pc = load("prchain_cap_483", ROOT / "bin/pr-chain")


def _acquire_slot_in_child(ready):
    slot = pc.acquire_resume_worker_slot(pc.resume_worker_limit())
    if slot is not None:
        ready.set()
        slot.close()


class ResumeGlobalCap(unittest.TestCase):
    def test_two_resume_passes_share_the_configured_cap(self):
        WORK.mkdir(parents=True, exist_ok=True)
        BOARD_CONFIG.write_text(json.dumps({"threads": 2}), encoding="utf-8")
        candidates = [(number, {"status": "WAITING-CI"}) for number in (441, 443, 445, 447)]
        both_scanned = threading.Barrier(2)
        two_started = threading.Event()
        third_started = threading.Event()
        lock = threading.Lock()
        claimed = set()
        active_numbers = set()
        release = {number: threading.Event() for number, _state in candidates}
        active = 0
        max_active = 0
        started = 0

        def scan(_probe):
            both_scanned.wait(120)
            return candidates

        def run(_globals, number, _args, **_kwargs):
            nonlocal active, max_active, started
            with lock:
                if number in claimed:
                    return "CLAIMED"
                claimed.add(number)
                active += 1
                started += 1
                active_numbers.add(number)
                max_active = max(max_active, active)
                if active >= 2:
                    two_started.set()
                if started >= 3:
                    third_started.set()
            release[number].wait(600)
            with lock:
                active -= 1
                active_numbers.remove(number)
            return "MERGED"

        patches = [
            patch.object(pc, "pr_state_files", return_value=[]),
            patch.object(pc, "STOPFILE", TMP / "no-stop"),
            patch.object(pc, "log"),
            patch.object(pc.CFG, "land_mode", "pr"),
            patch.object(pc.chain_engine.shared_steps, "init"),
            patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", side_effect=scan),
            patch.object(pc.chain_engine, "run", side_effect=run),
        ]
        for item in patches:
            item.start()
        children = [
            threading.Thread(target=pc.shared_resume_all, args=(types.SimpleNamespace(),), daemon=True)
            for _ in range(2)
        ]
        try:
            for child in children:
                child.start()
            self.assertTrue(two_started.wait(120), "two resume continuations never ran at once")
            with lock:
                first_number = next(iter(active_numbers))
            time.sleep(0.1)
            self.assertLessEqual(max_active, 2, f"configured limit is 2 but {max_active} continuations ran at once")
            release[first_number].set()
            self.assertTrue(third_started.wait(120), "a queued continuation did not start when a slot freed")
            self.assertLessEqual(max_active, 2, f"configured limit is 2 but {max_active} continuations ran at once")
        finally:
            for event in release.values():
                event.set()
            for child in children:
                child.join(120)
            for item in reversed(patches):
                item.stop()
        self.assertTrue(all(not child.is_alive() for child in children), "resume passes did not finish")

    def test_unusable_slot_dir_fails_one_continuation_not_the_pass(self):
        blocked = TMP / "blocked-work"
        blocked.mkdir(parents=True, exist_ok=True)
        (blocked / "resume-slots").write_text("a file where the slot directory belongs", encoding="utf-8")
        WORK.mkdir(parents=True, exist_ok=True)
        BOARD_CONFIG.write_text(json.dumps({"threads": 2}), encoding="utf-8")
        candidates = [(441, {"status": "WAITING-CI"}), (443, {"status": "WAITING-CI"})]
        ran = []

        def run(_globals, number, _args, **_kwargs):
            ran.append(number)
            return "MERGED"

        patches = [
            patch.object(pc, "WORK", blocked),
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
            results = pc.shared_resume_all(types.SimpleNamespace())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(ran, [])
        self.assertEqual(results, [(441, "RECOVERY-RETRY"), (443, "RECOVERY-RETRY")])

    def test_lowered_live_limit_counts_workers_holding_higher_slots(self):
        WORK.mkdir(parents=True, exist_ok=True)
        BOARD_CONFIG.write_text(json.dumps({"threads": 4}), encoding="utf-8")
        old_slots = [pc.acquire_resume_worker_slot(4) for _ in range(4)]
        old_slots[0].close()
        old_slots[1].close()
        BOARD_CONFIG.write_text(json.dumps({"threads": 2}), encoding="utf-8")
        stop = TMP / "lowered-limit-stop"
        context = multiprocessing.get_context("fork")
        ready = context.Event()
        with patch.object(pc, "STOPFILE", stop):
            child = context.Process(target=_acquire_slot_in_child, args=(ready,))
            try:
                child.start()
                self.assertFalse(
                    ready.wait(0.3),
                    "new child acquired a slot while two old workers exceeded the new limit of 2",
                )
            finally:
                stop.touch()
                child.join(120)
                for slot in old_slots[2:]:
                    slot.close()
                if child.is_alive():
                    child.terminate()
        self.assertFalse(child.is_alive(), "child did not stop waiting after STOP")

    def test_a_failed_flock_closes_the_slot_handle(self):
        handles = []

        def broken_flock(handle, _flags):
            handles.append(handle)
            raise OSError(errno.EIO, "flock failed")

        with patch.object(pc, "WORK", TMP / "flock-work"), patch.object(pc.fcntl, "flock", side_effect=broken_flock):
            self.assertRaises(OSError, pc.acquire_resume_worker_slot, 1)
        self.assertEqual(len(handles), 1)
        self.assertTrue(handles[0].closed, "the slot file stayed open after flock failed")


if __name__ == "__main__":
    unittest.main()
