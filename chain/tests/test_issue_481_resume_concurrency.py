"""#481: a blocked resume continuation does not hold up other ready PRs."""
import fixture_config  # noqa: I001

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
TMP = Path(tempfile.mkdtemp(prefix="resume-481-"))
WORK = TMP / "work"
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


pc = load("prchain_481", ROOT / "bin/pr-chain")


class SharedResumeConcurrency(unittest.TestCase):
    def test_second_ready_pr_starts_while_first_resume_is_blocked(self):
        WORK.mkdir(parents=True, exist_ok=True)
        (WORK / "board-config.json").write_text(json.dumps({"threads": 2}), encoding="utf-8")
        candidates = [
            (441, {"status": "WAITING-CI", "ci_settled": False}),
            (443, {"status": "WAITING-CI", "ci_settled": True}),
        ]
        first_started = threading.Event()
        second_started = threading.Event()
        release_first = threading.Event()

        def run(_globals, number, _args, **kwargs):
            state = kwargs["context"]["resume_candidates"][0][1]
            if number == 441:
                first_started.set()
                release_first.wait(600)
            elif state.get("ci_settled"):
                second_started.set()
            return "MERGED"

        patches = [
            patch.object(pc, "WORK", WORK),
            patch.dict(os.environ, {"PR_CHAIN_BOARD_CONFIG": str(WORK / "board-config.json")}),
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
        resume = threading.Thread(target=pc.shared_resume_all, args=(types.SimpleNamespace(),), daemon=True)
        try:
            resume.start()
            self.assertTrue(first_started.wait(120), "the first resume continuation never started")
            self.assertTrue(
                second_started.wait(120),
                "the second ready continuation did not start while the first resume was blocked",
            )
        finally:
            release_first.set()
            resume.join(120)
            for item in reversed(patches):
                item.stop()
        self.assertFalse(resume.is_alive(), "the resume pass did not finish after releasing the first continuation")

    def test_resume_continuations_respect_the_configured_worker_limit(self):
        WORK.mkdir(parents=True, exist_ok=True)
        (WORK / "board-config.json").write_text(json.dumps({"threads": 2}), encoding="utf-8")
        candidates = [
            (441, {"status": "WAITING-CI", "ci_settled": True}),
            (443, {"status": "WAITING-CI", "ci_settled": True}),
            (445, {"status": "WAITING-CI", "ci_settled": True}),
        ]
        started = {number: threading.Event() for number, _state in candidates}
        release = {number: threading.Event() for number, _state in candidates}
        active_lock = threading.Lock()
        active = 0
        max_active = 0

        def run(_globals, number, _args, **_kwargs):
            nonlocal active, max_active
            with active_lock:
                active += 1
                max_active = max(max_active, active)
            started[number].set()
            release[number].wait(600)
            with active_lock:
                active -= 1
            return "MERGED"

        patches = [
            patch.object(pc, "WORK", WORK),
            patch.dict(os.environ, {"PR_CHAIN_BOARD_CONFIG": str(WORK / "board-config.json")}),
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
        resume = threading.Thread(target=pc.shared_resume_all, args=(types.SimpleNamespace(),), daemon=True)
        try:
            resume.start()
            self.assertTrue(started[441].wait(120), "the first resume continuation never started")
            self.assertTrue(started[443].wait(120), "the second resume continuation never started")
            self.assertFalse(started[445].wait(0.1), "resume exceeded the configured two-worker limit")
            release[441].set()
            self.assertTrue(started[445].wait(120), "the queued continuation did not start when a worker freed")
            self.assertEqual(max_active, 2)
        finally:
            for event in release.values():
                event.set()
            resume.join(120)
            for item in reversed(patches):
                item.stop()
        self.assertFalse(resume.is_alive(), "the resume pass did not finish after releasing its workers")


if __name__ == "__main__":
    unittest.main()
