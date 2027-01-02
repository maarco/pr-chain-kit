"""The shared loop delegates each free slot to the normal auto selector."""

from __future__ import annotations
import fixture_config  # noqa: E402,I001

import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
os.environ.setdefault("KIT_WORK", tempfile.mkdtemp(prefix="shared-loop-import-"))

_loader = importlib.machinery.SourceFileLoader("pr_chain_loop_policy_test", str(ROOT / "bin" / "pr-chain-loop"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
loop = importlib.util.module_from_spec(_spec)
_loader.exec_module(loop)


class SharedLoopPolicyTests(unittest.TestCase):
    def _run_loop(self, threads: int, *, shared: bool, stop_command: str, external_chains: int = 0,
                  stop_delay: float = 0):
        with tempfile.TemporaryDirectory(prefix="loop-policy-") as directory:
            root = Path(directory)
            work = root / "work"
            work.mkdir()
            stop = work / "STOP"
            config = root / "board-config.json"
            config.write_text(json.dumps({"threads": threads}), encoding="utf-8")
            (work / "NO-BUILD").touch()
            calls = root / "calls.jsonl"
            stub = root / "chain-stub.py"
            stub.write_text(
                "import json, os, sys, time\n"
                "args=sys.argv[1:]\n"
                "with open(os.environ['LOOP_POLICY_CALLS'], 'a') as f: f.write(json.dumps(args)+'\\n')\n"
                "if args[0] == os.environ['LOOP_POLICY_STOP_COMMAND']:\n"
                f"    time.sleep({stop_delay!r})\n"
                "    open(os.environ['LOOP_POLICY_STOP'], 'w').close()\n"
                "print(\"RESULT: [('auto 1', 'IDLE')]\" if args[0] == 'auto' else 'RESULT: READY', flush=True)\n",
                encoding="utf-8",
            )

            loop.WORK = work
            loop.CFG = config
            loop.STOP = stop
            loop.CHAIN = str(stub)
            loop.UPDATE_ROOT = None
            loop.UPDATE_MODULE = None
            loop._reexec_if_selected = lambda **_kwargs: None
            loop.poll_budget = lambda: None
            loop.start_pause = lambda: 0
            loop.chains_out = lambda: external_chains
            loop_deadline = time.monotonic() + 60
            children = []
            spawn = loop.spawn_logged_current

            def tracked_spawn(log, command, *args, **kwargs):
                child = spawn(log, command, *args, **kwargs)
                if child is not None:
                    children.append(child[0])
                    if command == stop_command:
                        # Let this child write STOP before the loop can select another slot.
                        child[0].wait(timeout=60)
                return child

            def nap(_seconds):
                if external_chains:
                    stop.touch()
                    return
                deadline = min(loop_deadline, time.monotonic() + 0.05)
                while not stop.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not stop.exists() and time.monotonic() >= loop_deadline:
                    raise AssertionError("loop did not start the expected child")

            loop.nap = nap
            with patch.object(loop, "spawn_logged_current", tracked_spawn), \
                    patch.object(loop.config, "SHARED_CONFIG", {"workflow": {}} if shared else None), \
                    patch.dict(os.environ, {
                        "LOOP_POLICY_CALLS": str(calls),
                        "LOOP_POLICY_STOP": str(stop),
                        "LOOP_POLICY_STOP_COMMAND": stop_command,
                    }):
                loop.main()
            for child in children:
                child.wait(timeout=60)
            if not calls.exists():
                return []
            return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]

    def test_shared_loop_uses_normal_auto_entry_for_first_slot_at_any_thread_count(self):
        for threads in (1, 2):
            with self.subTest(threads=threads):
                calls = self._run_loop(threads, shared=True, stop_command="auto")
                started = [args for args in calls if args and args[0] in ("auto", "run")]
                self.assertEqual(len(started), 1, calls)
                self.assertEqual(started[0][:2], ["auto", "--land"], calls)

    def test_shared_auto_idle_result_is_recognized_for_loop_backoff(self):
        self.assertTrue(loop.built_nothing("[('auto 1', 'IDLE')]"))
        self.assertTrue(loop.built_nothing("[]"))
        self.assertTrue(loop.built_nothing("[('scout', 'skipped: recently scouted')]"))
        self.assertFalse(loop.built_nothing("[(71, 'READY')]"))

        with tempfile.TemporaryDirectory(prefix="loop-auto-slot-backoff-") as directory:
            loop.WORK = Path(directory)
            before = time.time()
            child = type("Child", (), {"returncode": 1})()
            log = loop.WORK / "logs" / "run-auto1.log"
            log.parent.mkdir()
            loop.slot_ended("auto1", child, log, 0)
            self.assertEqual(loop.slot_health()["auto1"]["no_result_streak"], 1)
            loop.slot_ended("auto1", child, log, 0)
            health = loop.slot_health()["auto1"]
            self.assertEqual(health["no_result_streak"], 2)
            self.assertGreaterEqual(health["next_start"], before + 30)

    def test_a_full_thread_limit_holds_resume_no_longer_than_new_work_needs(self):
        calls = self._run_loop(2, shared=True, stop_command="never", external_chains=2)
        maintenance = [args for args in calls if args[0] == "doctor"]
        self.assertEqual(len(maintenance), 1, calls)
        self.assertEqual(maintenance[0][:3], ["doctor", "--read-only", "--repo"], calls)
        work = [args for args in calls if args[0] != "doctor"]
        self.assertCountEqual([args[0] for args in work], ["resume", "batch-step"],
                              "resume and the batch turn start beside a full limit; new work does not")


if __name__ == "__main__":
    unittest.main()
