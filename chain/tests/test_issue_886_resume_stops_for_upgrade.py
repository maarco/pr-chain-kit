"""#886: a resume pass finishes started candidates and leaves the rest for an upgrade."""
import fixture_config  # noqa: I001

import importlib
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("resume_upgrade_886", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
updates = importlib.import_module("pr_chain_kit.updates")


class ResumeStopsForUpgradeTests(unittest.TestCase):
    def resume(self, *, request_repo=None, worker_limit=1, run_hook=None, unreadable_update=False,
               candidate_numbers=(11, 12, 13), land_mode="pr"):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            managed = Path(folder) / "managed"
            release = managed / "releases" / "v0.1.0"
            (release / "pr_chain_kit").mkdir(parents=True)
            (managed / "state").mkdir(parents=True)
            (managed / "bin").mkdir(parents=True)
            (managed / "bin" / "pr-chain").write_text("", encoding="utf-8")
            (managed / "current").symlink_to(release)
            request_path = managed / "state" / "upgrade-request.json"
            state_paths = {}
            files = []
            for number in candidate_numbers:
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI", "head": "a" * 40}), encoding="utf-8")
                state_paths[number] = path
                files.append(path)
            ran, returned_logs, batch_steps = [], [], []

            def run(number, *_args, **_kwargs):
                ran.append(number)
                if run_hook is not None:
                    run_hook(number, request_path)
                elif request_repo and number == 11:
                    request_path.write_text(json.dumps({
                        "target_version": "v0.2.0", "state": "draining", "repo_slug": request_repo,
                    }), encoding="utf-8")
                state_paths[number].write_text(json.dumps({"status": "DONE"}), encoding="utf-8")
                return "DONE"

            def batch_step(*_args, **kwargs):
                batch_steps.append(kwargs)
                return []

            with (
                patch.object(pc, "WORK", work), patch.object(pc, "ROOT", release),
                patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "slug", "org/app"), patch.object(pc.CFG, "land_mode", land_mode),
                patch.object(pc, "pr_state_files", return_value=files),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN", "headRefName": "feature"}),
                patch.object(pc.chain_engine.shared_steps, "init"),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
                patch.object(pc, "resume_worker_limit", return_value=worker_limit),
                patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "_run_workflow", side_effect=run),
                patch.object(pc, "batch_step", side_effect=batch_step),
                patch.object(pc, "log", side_effect=lambda message: returned_logs.append(message)),
                patch("builtins.print"),
                patch.object(updates, "upgrade_waits", side_effect=OSError("update state unavailable"))
                if unreadable_update else patch.object(updates, "upgrade_waits", wraps=updates.upgrade_waits),
            ):
                pc.shared_resume_all(types.SimpleNamespace(count=None))

            states = {number: json.loads(path.read_text(encoding="utf-8")) for number, path in state_paths.items()}
            return ran, states, returned_logs, batch_steps

    def test_waiting_upgrade_stops_before_the_next_candidate_and_preserves_its_save(self):
        ran, states, logs, _batch_steps = self.resume(request_repo="org/app")

        self.assertEqual(ran, [11])
        self.assertEqual(states[11]["status"], "DONE")
        self.assertEqual(states[12], {"status": "WAITING-CI", "head": "a" * 40})
        self.assertEqual(states[13], {"status": "WAITING-CI", "head": "a" * 40})
        self.assertEqual(
            [line for line in logs if line.startswith("upgrade waiting:")],
            ["upgrade waiting: 2 pull requests left for the next pass"],
        )

    def test_an_upgrade_waiting_for_another_repository_does_not_stop_the_pass(self):
        ran, _states, logs, _batch_steps = self.resume(request_repo="org/other")

        self.assertEqual(ran, [11, 12, 13])
        self.assertFalse(any(line.startswith("upgrade waiting:") for line in logs))

    def test_unreadable_update_state_keeps_the_pass_running(self):
        ran, _states, logs, _batch_steps = self.resume(unreadable_update=True)

        self.assertEqual(ran, [11, 12, 13])
        self.assertTrue(any("could not read the upgrade state" in line for line in logs))

    def test_final_batch_step_runs_after_the_drain_skips_queued_candidates(self):
        ran, _states, _logs, batch_steps = self.resume(request_repo="org/app", land_mode="batch")

        self.assertEqual(ran, [11])
        self.assertEqual(batch_steps, [{"run_chains": False}])

    def test_candidates_already_running_finish_but_queued_candidates_wait(self):
        started = {number: threading.Event() for number in (11, 12)}
        release = threading.Event()
        path_holder = []
        result = []

        def run_hook(number, request_path):
            if not path_holder:
                path_holder.append(request_path)
            if number in started:
                started[number].set()
                self.assertTrue(release.wait(10), "started candidate did not get released")

        worker = threading.Thread(
            target=lambda: result.append(self.resume(
                worker_limit=2, run_hook=run_hook, candidate_numbers=(11, 12, 13, 14),
            )), daemon=True,
        )
        worker.start()
        try:
            self.assertTrue(started[11].wait(10), "first candidate did not start")
            self.assertTrue(started[12].wait(10), "second candidate did not start")
            path_holder[0].write_text(json.dumps({
                "target_version": "v0.2.0", "state": "draining", "repo_slug": "org/app",
            }), encoding="utf-8")
        finally:
            release.set()
            worker.join(10)

        self.assertFalse(worker.is_alive(), "resume pass did not finish")
        ran, states, logs, _batch_steps = result[0]
        self.assertEqual(sorted(ran), [11, 12])  # two workers start side by side, in either order
        self.assertEqual(states[13], {"status": "WAITING-CI", "head": "a" * 40})
        self.assertEqual(states[14], {"status": "WAITING-CI", "head": "a" * 40})
        self.assertEqual(
            [line for line in logs if line.startswith("upgrade waiting:")],
            ["upgrade waiting: 2 pull requests left for the next pass"],
        )


if __name__ == "__main__":
    unittest.main()
