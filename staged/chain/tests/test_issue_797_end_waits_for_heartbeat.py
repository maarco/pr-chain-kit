"""The end of a run waits for its own heartbeat instead of losing its approval to it (#797)."""

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
import shared_steps
from shared_checkpoint import OwnershipLost, WorkerSupervisor
from test_shared_checkpoint import make_finish_context, make_pr_claim_fixture

WAITS = {"group": "waiting", "means": "waits"}


def waits(seconds):
    return patch.dict(shared_checkpoint.config.CFG.tuning, {"ownership_wait_seconds": seconds})


class OneFailedHeartbeatTest(unittest.TestCase):
    def supervisor(self, heartbeat, *, background=True):
        made = WorkerSupervisor(heartbeat=heartbeat, heartbeat_interval=0.02, heartbeat_retry_interval=0.02, poll_interval=0.005)
        self.addCleanup(made.stop)
        return made.start(background=background)

    def test_the_next_heartbeat_answers(self):
        answers, asked = iter([TimeoutError("no answer from the host")]), threading.Event()

        def heartbeat():
            failure = next(answers, None)
            if failure:
                raise failure
            asked.wait(5)  # the second one is still under way when the run asks
            return True

        made = self.supervisor(heartbeat)
        self.assertFalse(made.ownership_verified)
        threading.Timer(0.05, asked.set).start()
        made.assert_owned()
        self.assertTrue(made.ownership_verified)

    def test_the_ownership_wait_stays_within_one_minute(self):
        self.assertLessEqual(shared_checkpoint.OWNERSHIP_WAIT, 60)

    def test_a_lost_claim_is_refused_at_once(self):
        answers = iter([True])
        made = self.supervisor(lambda: next(answers, False))
        made._thread.join(5)
        with waits(60), self.assertRaises(OwnershipLost):
            made.assert_owned()

    def test_no_answer_in_time_is_refused(self):
        def heartbeat():
            raise TimeoutError("no answer from the host")

        made = self.supervisor(heartbeat)
        with waits(0.1), self.assertRaises(OwnershipLost):
            made.assert_owned()

    def test_nothing_to_wait_for_without_a_heartbeat_thread(self):
        def heartbeat():
            raise TimeoutError("no answer from the host")

        made = self.supervisor(heartbeat, background=False)
        with waits(60), self.assertRaises(OwnershipLost):
            made.assert_owned()


class OpenWriteAtTheEndTest(unittest.TestCase):
    """The run ends BATCH-READY while its own heartbeat writes a comment."""

    def end(self, *, wait, reads_until_done=None, settles=False, run_id="run-a"):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root, self.logs, self.reads, self.settled = Path(folder.name), [], 0, 0
        _, repo, resource, head, _, policy, _, authority, info = make_pr_claim_fixture(root / "remote", 797)
        ctx, _ = make_finish_context(root / "host", repo, authority, resource, policy, info, head, "run-a", {"head": head})
        ctx.pc.log, ctx.pc.RETRYABLE = self.logs.append, ("RECOVERY-RETRY",)
        ctx.head = ctx.first_head = head
        real_read, real_verify = authority.read, shared_steps._verify_final_pr_head

        def finish_write():
            current = real_read(resource)
            if current.record.pending_effect:
                authority.finish_effect(current, "heartbeat:6", {"url": "comment"})

        def read(target):
            if self.begun:
                self.reads += 1
                if self.reads == reads_until_done:
                    finish_write()
            return real_read(target)

        def verify(*args, **more):  # the heartbeat starts its comment just before the last step reads the claim
            if not self.begun:
                authority.begin_effect(real_read(resource), "heartbeat:6", "stage-comment", {})
                self.begun = True
            return real_verify(*args, **more)

        def settle(_ctx, _snapshot):
            self.settled += 1
            if settles:
                finish_write()
            return settles

        self.begun = False
        with patch.object(shared_steps, "_visibility", lambda *_args, **_more: None), \
                patch.object(shared_steps, "_reconcile_pending_effect", settle), \
                waits(wait), \
                patch.object(authority, "read", read), patch.object(shared_steps, "_verify_final_pr_head", verify):
            shared_steps._publish_checkpoint_from_worktree(ctx, ctx.shared.owner, repo)
            ended = shared_steps.finish(ctx, "BATCH-READY", WAITS)
        claim = real_read(resource).record
        return ended, claim.lifecycle.value, claim.wake_condition

    def test_a_write_that_finishes_soon(self):
        self.assertEqual(self.end(wait=60, reads_until_done=3), ("BATCH-READY", "waiting", "status:BATCH-READY"), self.logs)
        self.assertEqual(self.settled, 0)

    def test_a_heartbeat_cannot_open_a_write_after_the_final_empty_read(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        _, repo, resource, head, _, policy, _, authority, _info = make_pr_claim_fixture(root / "remote", 797)
        ctx, _ = make_finish_context(root / "host", repo, authority, resource, policy, {}, head, "run-a", {"head": head})
        owner = ctx.shared.owner
        heartbeat_started, remote_read, effect_started = threading.Event(), threading.Event(), threading.Event()
        calls = 0

        def heartbeat():
            nonlocal calls
            calls += 1
            if calls == 1 or calls > 2:
                return True
            heartbeat_started.set()
            while not owner.supervisor.stopped and not remote_read.is_set():
                remote_read.wait(0.005)
            authority.begin_effect(authority.read(resource), "heartbeat:2", "stage-comment", {})
            effect_started.set()
            return True

        owner.supervisor = WorkerSupervisor(heartbeat=heartbeat, heartbeat_interval=0.01, poll_interval=0.001).start()
        self.addCleanup(owner.supervisor.release)
        self.assertTrue(heartbeat_started.wait(60))

        def remote_checkpoint(_ctx, _resource):
            remote_read.set()
            self.assertTrue(effect_started.wait(60))

        def publish(_ctx, _owner, _path, *, pinned_head=None):
            pending = authority.read(resource).record.pending_effect
            return SimpleNamespace(status="pending" if pending else "confirmed")

        def finish_on_poll(_seconds):
            current = authority.read(resource)
            if current.record.pending_effect:
                authority.finish_effect(current, "heartbeat:2", {"url": "comment"})

        real_monotonic = shared_steps.time.monotonic
        with patch.object(shared_steps, "_verify_final_pr_head", return_value=({}, head)), \
                patch.object(shared_steps, "_checkpoint_workflow_state", return_value={"head": head}), \
                patch.object(shared_steps, "_read_remote_checkpoint", side_effect=remote_checkpoint), \
                patch.object(shared_steps, "_publish_checkpoint_from_worktree", side_effect=publish), \
                patch.object(shared_steps, "time") as time_mock, \
                patch.dict(shared_checkpoint.config.CFG.tuning, {"ownership_wait_seconds": 60}):
            time_mock.monotonic.side_effect = real_monotonic
            time_mock.sleep.side_effect = finish_on_poll
            result = shared_steps._final_parked_checkpoint(ctx, owner)

        self.assertEqual(result.status, "confirmed", getattr(result, "detail", None))

    def test_a_write_that_stays_open_is_settled(self):
        self.assertEqual(self.end(wait=0, settles=True), ("BATCH-READY", "waiting", "status:BATCH-READY"), self.logs)
        self.assertEqual(self.settled, 1)

    def test_retry_comment_is_settled_while_ownership_is_uncertain(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        _, repo, resource, head, _, policy, _, authority, info = make_pr_claim_fixture(root / "remote", 797)
        ctx, _ = make_finish_context(root / "host", repo, authority, resource, policy, info, head, "run-a", {"head": head})
        owner = ctx.shared.owner
        write_started, finish_write = threading.Event(), threading.Event()
        calls = 0

        def heartbeat():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise TimeoutError("transient heartbeat failure")
            if calls == 3:
                authority.begin_effect(authority.read(resource), "heartbeat:3", "stage-comment", {})
                write_started.set()
                finish_write.wait(5)
            return True

        owner.supervisor = WorkerSupervisor(
            heartbeat=heartbeat,
            heartbeat_interval=0.01,
            heartbeat_retry_interval=0.01,
            poll_interval=0.001,
        ).start()
        self.addCleanup(owner.supervisor.stop)
        self.addCleanup(finish_write.set)
        self.assertTrue(write_started.wait(5))
        settled = []

        def settle(_ctx, snapshot):
            settled.append(True)
            authority.finish_effect(snapshot, "heartbeat:3", {"url": "comment"})
            finish_write.set()
            return True

        with waits(0.05), \
                patch.object(shared_steps, "_verify_final_pr_head", return_value=({}, head)), \
                patch.object(shared_steps, "_checkpoint_workflow_state", return_value={"head": head}), \
                patch.object(shared_steps, "_read_remote_checkpoint", return_value=None), \
                patch.object(shared_steps, "_publish_checkpoint_from_worktree", return_value=SimpleNamespace(status="confirmed")), \
                patch.object(shared_steps, "_reconcile_pending_effect", settle):
            result = shared_steps._final_parked_checkpoint(ctx, owner)

        self.assertEqual(result.status, "confirmed", getattr(result, "detail", None))
        self.assertEqual(settled, [True])

    def test_a_write_that_cannot_be_settled_keeps_the_claim(self):
        ended, lifecycle, _ = self.end(wait=0)
        self.assertEqual((ended, lifecycle), ("RECOVERY-RETRY", "working"))
        self.assertIn("leaving the claim recoverable: claim is missing or has an unresolved provider effect", "\n".join(self.logs))

    def test_the_write_of_another_run_is_left_alone(self):
        claim = SimpleNamespace(record=SimpleNamespace(generation="g", run_id="run-b", pending_effect={"kind": "stage-comment"}))
        owner = SimpleNamespace(authority=SimpleNamespace(read=lambda _resource: claim), resource=None, generation="g", run_id="run-a")
        with patch.object(shared_steps, "_reconcile_pending_effect", side_effect=AssertionError("settled another run's write")), \
                patch.object(shared_steps.time, "sleep", side_effect=AssertionError("waited for another run's write")):
            self.assertFalse(shared_steps._own_write_is_finished(None, owner, 60))

    def test_an_open_merge_is_not_waited_for(self):
        """The run itself sent it, so nobody can finish it while the run waits."""
        claim = SimpleNamespace(record=SimpleNamespace(generation="g", run_id="run-a", pending_effect={"kind": "github-land"}))
        owner = SimpleNamespace(authority=SimpleNamespace(read=lambda _resource: claim), resource=None, generation="g", run_id="run-a")
        with patch.object(shared_steps, "_reconcile_pending_effect", side_effect=AssertionError("settled a merge")), \
                patch.object(shared_steps.time, "sleep", side_effect=AssertionError("waited for a merge")):
            self.assertFalse(shared_steps._own_write_is_finished(None, owner, 60))


if __name__ == "__main__":
    unittest.main()
