"""#741: the batch gets a loop turn even while both resume children are busy."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def load_loop():
    loader = importlib.machinery.SourceFileLoader("prloop_741", str(ROOT / "bin/pr-chain-loop"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("prloop_741", loader))
    loader.exec_module(module)
    return module


loop = load_loop()
loop.UPDATE_ROOT = None


class BatchLoopTurn(unittest.TestCase):
    def test_batch_step_runs_while_both_resume_children_are_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            loop.WORK = work
            loop.STOP = work / "STOP"
            now = [1.0]
            starts = []
            both_busy_at = [None]

            class Process:
                pid = 0

                def __init__(self, done=False):
                    self.done = done
                    self.returncode = 0

                def poll(self):
                    return 0 if self.done else None

            def spawn(log, *args, **kwargs):
                command = args[0]
                starts.append((now[0], command))
                if command == "resume" and sum(cmd == "resume" for _, cmd in starts) == 2:
                    both_busy_at[0] = now[0]
                if command == "batch-step" and both_busy_at[0] is not None:
                    loop.STOP.touch()
                    return Process(done=True), 0
                return Process(done=command == "batch-step"), 0

            def nap(seconds):
                now[0] += seconds
                if now[0] > 1000:
                    loop.STOP.touch()

            loop.spawn_logged_current = spawn
            loop.chains_out = lambda: 0
            loop.threads = lambda: 2
            loop.poll_budget = lambda: None
            loop.start_pause = lambda: 0
            loop.backoff_until = lambda _slot: 0
            loop.time.time = lambda: now[0]
            loop.time.sleep = lambda _seconds: None
            loop.nap = nap
            with patch.dict(loop.config.CFG.tuning, {"batch_gap_seconds": 20}):
                loop.main()

        batch_starts = [at for at, command in starts if command == "batch-step"]
        self.assertIsNotNone(both_busy_at[0], starts)
        self.assertTrue(batch_starts, "the loop never started a dedicated batch-step turn")
        while_busy = [at for at in batch_starts if at >= both_busy_at[0]]
        self.assertTrue(while_busy, starts)
        self.assertLessEqual(min(while_busy) - both_busy_at[0], 25, starts)


if __name__ == "__main__":
    unittest.main()
