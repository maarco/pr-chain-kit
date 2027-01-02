"""#719: a resume pass started the way the loop starts it takes every parked PR, not only the lowest number."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue719_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class ResumeEveryParkedPR(unittest.TestCase):
    def command(self, *args):
        """Run the real command line with three parked PRs; return the numbers whose chain started."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (12, 13, 14):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI"}))
            started = []

            def run_chain(_globals, number, _args, **_kwargs):
                started.append(number)
                return "IDLE"

            shared = pc.chain_engine.shared_steps
            with (
                patch.object(sys, "argv", ["pr-chain", *args]),
                patch.object(pc, "WORK", work),
                patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "pr"),
                patch.object(pc, "backup_config"),
                patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                patch.object(pc, "resume_worker_limit", return_value=2),
                patch.object(pc, "acquire_resume_worker_slot", side_effect=lambda _limit: types.SimpleNamespace(close=lambda: None)),
                patch.object(shared, "init"),
                patch.object(shared, "remote_resume_candidates", return_value=[]),
                patch.object(pc.chain_engine, "run", side_effect=run_chain),
                patch("builtins.print"),
            ):
                pc.main()
            return sorted(started)

    def test_the_loops_own_command_resumes_every_parked_pr(self):
        loop = (ROOT / "bin/pr-chain-loop").read_text()
        started_with = re.findall(r'spawn_logged_current\(log, "resume"((?:, "[^"]*")*)', loop)
        self.assertEqual(len(started_with), 1, "the loop starts resume in one place")
        extra = re.findall(r'"([^"]*)"', started_with[0])
        self.assertEqual(self.command("resume", *extra), [12, 13, 14])

    def test_a_count_still_limits_the_pass(self):
        self.assertEqual(self.command("resume", "--count", "1"), [12])
        self.assertEqual(self.command("resume", "--count", "2"), [12, 13])

    def test_auto_still_takes_one_by_default(self):
        with (
            patch.object(sys, "argv", ["pr-chain", "auto"]),
            patch.object(pc, "backup_config"),
            patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
            patch.object(pc, "_run_workflow", return_value="BATCH-READY") as run,
            patch("builtins.print"),
        ):
            pc.main()
        self.assertEqual(run.call_count, 1)

    def test_resume_workers_leave_room_for_loop_auto_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (12, 13, 14):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI"}))

            active = peak = 0
            active_lock = threading.Lock()
            auto_started = threading.Event()
            release_auto = threading.Event()

            def run_chain(_globals, number, _args, **_kwargs):
                nonlocal active, peak
                with active_lock:
                    active += 1
                    peak = max(peak, active)
                if number == 11:
                    auto_started.set()
                    release_auto.wait(600)
                else:
                    time.sleep(0.05)
                with active_lock:
                    active -= 1
                return "IDLE"

            shared = pc.chain_engine.shared_steps
            auto = threading.Thread(target=run_chain, args=(None, 11, None))
            with (
                patch.object(sys, "argv", ["pr-chain", "resume"]),
                patch.object(pc, "WORK", work),
                patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "pr"),
                patch.object(pc, "backup_config"),
                patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                patch.object(pc, "resume_worker_limit", return_value=2),
                patch.object(pc, "acquire_resume_worker_slot", side_effect=lambda _limit: types.SimpleNamespace(close=lambda: None)),
                patch.object(shared, "init"),
                patch.object(shared, "remote_resume_candidates", return_value=[]),
                patch.object(pc.chain_engine, "run", side_effect=run_chain),
                patch("builtins.print"),
            ):
                auto.start()
                self.assertTrue(auto_started.wait(120), "the loop auto workflow did not start")
                try:
                    pc.main()
                finally:
                    release_auto.set()
                    auto.join(120)

            self.assertFalse(auto.is_alive(), "the loop auto workflow did not finish")
            self.assertLessEqual(peak, 2, f"resume and auto exceeded threads=2: peak={peak}")

    def test_a_second_resume_process_gets_a_slot_while_the_first_is_stuck(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            asked = []
            real = pc.acquire_resume_worker_slot

            def acquire(limit):
                asked.append(limit)
                return real(limit)

            path = work / "prs" / "12" / "STATE.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"status": "WAITING-CI"}))
            shared = pc.chain_engine.shared_steps
            with (
                patch.object(pc, "WORK", work),
                patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "pr"),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                patch.object(pc, "resume_worker_limit", return_value=2),
                patch.object(pc, "acquire_resume_worker_slot", side_effect=acquire),
                patch.object(shared, "init"),
                patch.object(shared, "remote_resume_candidates", return_value=[]),
                patch.object(pc.chain_engine, "run", side_effect=lambda *_a, **_k: "IDLE"),
                patch("builtins.print"),
            ):
                stuck = real(2)  # the first resume process, busy with one PR's fixer
                done = []
                second = threading.Thread(target=lambda: done.append(pc.resume_all(types.SimpleNamespace(count=None))),
                                          daemon=True)
                second.start()
                second.join(120)
                finished = bool(done)
                stuck.close()
                second.join(120)
            self.assertTrue(finished, f"the second resume process waited for the first (asked for a slot with limits {asked})")


loop_loader = importlib.machinery.SourceFileLoader("issue719_loop", str(ROOT / "bin/pr-chain-loop"))
loop = importlib.util.module_from_spec(importlib.util.spec_from_loader(loop_loader.name, loop_loader))
loop_loader.exec_module(loop)


class LoopTurns(unittest.TestCase):
    """The real loop with a fake clock: resume starts on time, new work keeps a thread, and the limit is passed by two at most."""

    def starts(self, threads, resume_takes, auto_takes=300, hours=6, built_nothing=False):
        now, started, live = [1000.0], [], []

        class Child:
            returncode = 0
            pid = 0

            def __init__(self, seconds):
                self.end = now[0] + seconds
                self.command = None
                live.append(self)

            def poll(self):
                return 0 if now[0] >= self.end else None

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            peak = [0]

            def spawn(_log, command, *_args, **_kwargs):
                takes = (resume_takes(sum(kind == "resume" for _, kind in started)) if command == "resume"
                         else 1 if command == "batch-step" else auto_takes)
                started.append((now[0] - 1000, command))
                child = Child(takes)
                child.command = command
                peak[0] = max(peak[0], sum(c.command not in ("batch-step", "doctor") and c.poll() is None for c in live))
                return child, 0

            def nap(seconds):
                now[0] += max(seconds, 1)
                if now[0] > 1000 + hours * 3600:
                    (work / "STOP").touch()

            clock = types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], strftime=time.strftime,
                                          localtime=time.localtime, sleep=lambda s: now.__setitem__(0, now[0] + s))
            with (
                patch.object(loop, "time", clock), patch.object(loop, "WORK", work), patch.object(loop, "STOP", work / "STOP"),
                patch.object(loop, "UPDATE_ROOT", None), patch.object(loop, "UPDATE_MODULE", None),
                patch.object(loop, "spawn_logged_current", spawn), patch.object(loop, "nap", nap),
                patch.object(loop, "threads", lambda: threads), patch.object(loop, "chains_out", lambda: 0),
                patch.object(loop, "poll_budget", lambda: None), patch.object(loop, "start_pause", lambda: 0),
                patch.object(loop, "say", lambda *_: None), patch.object(loop, "slot_ended", lambda *_: None),
                patch.object(loop, "ended", lambda *_: ""), patch.object(loop, "last_result", lambda *_: "READY"),
                patch.object(loop, "built_nothing", lambda _: built_nothing),
            ):
                loop.main()
        self.assertLessEqual(peak[0], threads + 2)  # PR work; scheduled doctor maintenance uses no PR slot
        return started

    def count(self, started, command):
        return sum(kind == command for _, kind in started)

    def test_long_resume_passes_do_not_starve_new_work(self):
        for threads in (1, 2, 3):
            with self.subTest(threads=threads):
                started = self.starts(threads, lambda _: 600)
                self.assertGreater(self.count(started, "auto"), 15, started)
                self.assertGreater(self.count(started, "resume"), 15, started)
                batch_starts = [when for when, kind in started if kind == "batch-step"]
                self.assertGreater(len(batch_starts), 15, started)
                self.assertLessEqual(max(b - a for a, b in pairwise(batch_starts)), 180, started)

    def test_a_stuck_resume_leaves_room_for_a_second_one_and_for_new_work(self):
        started = self.starts(3, lambda n: 10**9 if n == 0 else 60)
        self.assertGreater(self.count(started, "auto"), 15, started)
        self.assertGreater(self.count(started, "resume"), 15, started)

    def test_long_chains_on_every_thread_do_not_hold_back_resume(self):
        for threads in (1, 2, 6):
            with self.subTest(threads=threads):
                started = self.starts(threads, lambda _: 60, auto_takes=7200)
                at = [when for when, kind in started if kind == "resume"]
                self.assertLess(max(b - a for a, b in zip(at, at[1:])), 300, "an approved PR waited for a long chain")

    def long_pass(self, batch_step, during=lambda work, number: None):
        """Resume #12, #13 and #14 with the real pass; #12 and #14 take 20 minutes. Returns what ran, in order."""
        order, clock = [], [0.0]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (12, 13, 14):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI"}))

            def run(_globals, number, *_args, **_kwargs):
                order.append(number)
                clock[0] += 1200 if number != 13 else 1
                during(work, number)
                return "IDLE"

            def step(_a, **_kwargs):
                order.append("batch")
                return batch_step(order) or []

            shared = pc.chain_engine.shared_steps
            with (
                patch.object(pc, "WORK", work), patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "batch"), patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                patch.object(pc, "acquire_resume_worker_slot", side_effect=lambda _limit: types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "batch_step", side_effect=step),
                patch.object(pc.time, "monotonic", side_effect=lambda: clock[0]),
                patch.object(shared, "init"), patch.object(shared, "remote_resume_candidates", return_value=[]),
                patch.object(pc.chain_engine, "run", side_effect=run), patch("builtins.print"),
            ):
                pc.resume_all(types.SimpleNamespace(count=None))
        return order

    def test_approved_prs_land_between_long_resumes(self):
        self.assertEqual(self.long_pass(lambda _order: None), [12, "batch", 13, 14, "batch"])

    def test_a_failed_batch_step_does_not_end_the_pass(self):
        def fails_once(order):
            if order.count("batch") == 1:
                raise RuntimeError("the batch is busy")

        self.assertEqual(self.long_pass(fails_once), [12, "batch", 13, 14, "batch"])

    def test_an_engine_error_in_the_batch_step_leaves_no_owner_behind(self):
        released = []
        owner = types.SimpleNamespace(generation="g20", stopped=False, active_worker=(None, None),
                                      supervisor=types.SimpleNamespace(release=lambda: released.append(True)))

        def chain(_number, *_args, **_kwargs):
            pc.set_shared_owner(owner)
            raise RuntimeError("the engine stopped")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            with (
                patch.object(pc, "WORK", work), patch.object(pc, "BATCH", work / "batch.json"), patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False), patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN", "baseRefName": pc.CFG.branch, "labels": []}),
                patch.object(pc, "branch_head", return_value="b" * 40), patch.object(pc, "batch_plan"),
                patch.object(pc, "batch_ready", return_value={20: {"status": "BATCH-READY", "gate_head": "a" * 40}}),
                patch.object(pc, "_shared_batch_finish_claims"), patch.object(pc, "run_chain", side_effect=chain) as ran,
                patch.object(pc, "die", return_value="ERROR"), patch("builtins.print"),
            ):
                self.addCleanup(pc.set_shared_owner, None)
                pc._batch_step_body(types.SimpleNamespace(count=None))
                self.assertEqual(ran.call_count, 1)
                self.assertIsNone(pc.current_shared_owner(), "the next resume would run under the owner of #20")
        self.assertTrue(released and owner.stopped, "the helper of #20 keeps its claim alive")

    def test_a_pr_approved_during_the_pass_is_left_to_its_batch(self):
        steps = pc.chain_engine.shared_steps
        claim = types.SimpleNamespace(oid="c1", record=types.SimpleNamespace(
            generation="g1", resource=types.SimpleNamespace(kind=types.SimpleNamespace(value="pr"), number=13)))

        saved = types.SimpleNamespace(claim_snapshot=claim, manifest={"workflow_state": {"saved_state": {"status": "BATCH-READY"}}})

        def taken(listed, land_mode="batch"):
            ctx = types.SimpleNamespace(
                pc=types.SimpleNamespace(CFG=types.SimpleNamespace(land_mode=land_mode)), external_entry="resume",
                external_context={"resume_candidates": [(13, {"status": listed})]})
            with (
                patch.object(steps, "_record_value", side_effect=lambda _snapshot, name: {"wake_condition": "status:BATCH-READY"}.get(name)),
                patch.object(steps, "_claim_lifecycle", return_value="waiting"), patch.object(steps, "_limit_park", return_value=False),
                patch.object(steps, "_read_remote_checkpoint", return_value=saved),
                patch.object(steps, "_clear_checkpoint_mismatch_reason"),
                patch.object(steps, "_machine_park_wakes", return_value=None),
            ):
                return steps._wake_satisfied(ctx, {"kind": "pr", "number": 13}, claim)[1]

        self.assertFalse(taken("WAITING-CI"), "a long pass took back a pull request that waits for its batch")
        self.assertTrue(taken("BATCH-READY"), "the batch step's own pull requests stay reachable")
        self.assertTrue(taken("WAITING-CI", land_mode="pr"))

    def test_resume_keeps_running_while_there_is_no_new_work(self):
        started = self.starts(2, lambda _: 60, auto_takes=20, built_nothing=True)
        self.assertGreater(self.count(started, "resume"), 60, started)


if __name__ == "__main__":
    unittest.main()
