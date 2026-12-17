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
                release_first.wait(5)
            elif state.get("ci_settled"):
                second_started.set()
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
        resume = threading.Thread(target=pc.shared_resume_all, args=(types.SimpleNamespace(),), daemon=True)
        try:
            resume.start()
            self.assertTrue(first_started.wait(2), "the first resume continuation never started")
            self.assertTrue(
                second_started.wait(0.25),
                "the second ready continuation did not start while the first resume was blocked",
            )
        finally:
            release_first.set()
            resume.join(2)
            for item in reversed(patches):
                item.stop()
        self.assertFalse(resume.is_alive(), "the resume pass did not finish after releasing the first continuation")


if __name__ == "__main__":
    unittest.main()
