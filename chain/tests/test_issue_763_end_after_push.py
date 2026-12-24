"""A run that ends right after its fixer pushed closes its claim (#763)."""

import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_steps
import shared_steps
from test_shared_checkpoint import git, make_finish_context, make_pr_claim_fixture

WAITS = {"group": "waiting", "means": "waits"}
OLD, NEW = "a" * 40, "b" * 40


class HeadAfterAPushTest(unittest.TestCase):
    """The step that pushed knows the new head, so the run can end there."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "STATE.json"
        self.state.write_text("{}")
        self.pc = SimpleNamespace(DRY=True, LAND_FIX_CAP=2, WORK=Path(folder.name), log=lambda *_: None, ledger=lambda **_: None,
                                  set_state=lambda *_args, **_fields: None, state_path=lambda _pr: self.state,
                                  fix=lambda *_args, **_more: (NEW, "pushed"), main_only_move=lambda *_: False)
        self.ctx = SimpleNamespace(pc=self.pc, pr=7, head=OLD, cur=OLD, vp=Path("verdict.md"), gp=Path("verdict.md"), src="review",
                                   how="audit", fixed_in=None, extra="", why=None, counts=defaultdict(int, rounds=4, land_laps=1),
                                   a=SimpleNamespace(fix_model="fixer"))

    def test_the_fixer(self):
        with patch.object(chain_steps, "_model", lambda *_: "fixer"):
            self.assertEqual(chain_steps.agent_fix(self.ctx, {"role": "fix"}), "fixed")
        self.assertEqual(self.ctx.head, NEW)

    def test_the_landing_fixer(self):
        with patch.object(chain_steps, "_model", lambda *_: "fixer"):
            self.assertEqual(chain_steps.agent_land_fix(self.ctx, {"role": "fix"}), "pushed_code")
        self.assertEqual(self.ctx.head, NEW)


class EndOfARunTest(unittest.TestCase):
    def run_that_ends(self, *, head, status="RESTING", prepare=lambda *_: None, retryable=("RECOVERY-RETRY",)):
        """Someone pushed after the run saved its work; the run ends and believes in `head`."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root, logs = Path(folder.name), []
        _, repo, resource, first, _, policy, _, self.authority, info = make_pr_claim_fixture(root / "remote", 763)
        ctx, _ = make_finish_context(root / "host", repo, self.authority, resource, policy, info, first, "run-a", {"head": first})
        ctx.pc.log, ctx.pc.RETRYABLE = logs.append, retryable
        with patch.object(shared_steps, "_visibility", lambda *_args, **_more: None):
            self.saved = shared_steps._publish_checkpoint_from_worktree(ctx, ctx.shared.owner, repo).checkpoint_oid
            git(repo, "commit", "--allow-empty", "-m", "a push")
            git(repo, "push", "origin", info["headRefName"])
            info["headRefOid"] = git(repo, "rev-parse", "HEAD")
            ctx.head = ctx.first_head = {"new": info["headRefOid"], "old": first, "unknown": None}[head]
            prepare(ctx, resource)
            self.ended = shared_steps.finish(ctx, status, WAITS)
        self.logs, self.resource = "\n".join(logs), resource
        return self.authority.read(resource)

    def test_a_run_that_knows_the_new_head_is_parked(self):
        claim = self.run_that_ends(head="new").record
        self.assertEqual((self.ended, claim.lifecycle.value, claim.wake_condition), ("RESTING", "waiting", "status:RESTING"))

    def test_a_run_that_does_not_know_it_gives_the_claim_back(self):
        for head in ("old", "unknown"):
            with self.subTest(head=head):
                claim = self.run_that_ends(head=head)
                self.assertEqual((self.ended, claim.record.lifecycle.value), ("RECOVERY-RETRY", "released"), self.logs)
                self.assertEqual(claim.record.checkpoint_oid, self.saved)
                self.assertIn("gives the claim back", self.logs)
                taken = self.authority.acquire(self.resource, "host-b", "run-b", expected_oid=claim.oid, allow_released=True,
                                               owned_branch_ref=claim.record.owned_branch_ref)
                self.assertEqual(taken.record.lifecycle.value, "claimed")

    def test_an_open_write_keeps_the_claim(self):
        def open_write(ctx, resource):
            self.authority.begin_effect(self.authority.read(resource), "cli:1", "github-command", {})

        claim = self.run_that_ends(head="old", prepare=open_write).record
        self.assertEqual((self.ended, claim.lifecycle.value), ("RECOVERY-RETRY", "working"))
        self.assertIsNotNone(claim.pending_effect)

    def test_a_machine_failure_keeps_the_claim(self):
        """The takeover after 45 minutes is the only pause between its retries; without it an outage uses them all up."""
        for retryable in (("RECOVERY-RETRY",), ("ERROR",)):  # a saved workflow may not mark it retryable (#748)
            with self.subTest(retryable=retryable):
                claim = self.run_that_ends(head="unknown", status="RECOVERY-RETRY", retryable=retryable).record
                self.assertEqual((self.ended, claim.lifecycle.value), ("RECOVERY-RETRY", "working"))
                self.assertIn("leaving the claim recoverable", self.logs)

    def test_a_non_machine_retryable_end_gives_the_claim_back(self):
        claim = self.run_that_ends(
            head="old", status="NO-VERDICT", retryable=("RECOVERY-RETRY", "NO-VERDICT")
        )
        self.assertEqual((self.ended, claim.record.lifecycle.value), ("RECOVERY-RETRY", "released"), self.logs)
        self.assertEqual(claim.record.checkpoint_oid, self.saved)
        taken = self.authority.acquire(
            self.resource,
            "host-b",
            "run-b",
            expected_oid=claim.oid,
            allow_released=True,
            owned_branch_ref=claim.record.owned_branch_ref,
        )
        self.assertEqual(taken.record.lifecycle.value, "claimed")

    def test_a_worker_at_work_keeps_the_claim(self):
        def worker(ctx, resource):
            ctx.shared.owner.supervisor.checkpoint_now = lambda: SimpleNamespace(status="rejected", detail="busy")
            ctx.pc.shared_active_worker = lambda: (None, 1)

        claim = self.run_that_ends(head="old", prepare=worker).record
        self.assertEqual((self.ended, claim.lifecycle.value), ("RECOVERY-RETRY", "working"))


if __name__ == "__main__":
    unittest.main()
