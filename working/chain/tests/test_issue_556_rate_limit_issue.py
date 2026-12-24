"""Rate-limited issue recovery must reach claim without taking unrelated work."""
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
import test_shared_intake
from shared_authority import ClaimLifecycle


class IssueRateLimitRecovery(unittest.TestCase):
    def setUp(self):
        self.fixture = test_shared_intake.SharedIntakeTest('test_failed_issue_wakes_only_with_changed_evidence_and_same_claim')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        self.parked = f.explicit_parked_issue(checkpoint_oid=None)
        self.parked.record.wake_condition = 'status:RECOVERY-RETRY'
        self.parked.record.park_reason = 'GitHub rate limit: paused until 16:08:44 (graphql, secondary)'
        self.parked.record.linked_resources = ()
        f.pc.LIMIT_WHY = re.compile(r'GitHub rate limit: paused', re.IGNORECASE)
        f.ctx.external_entry = 'auto'
        f.ctx.external_context = {'environment_id': 'retry-host', 'run_id': 'retry-run'}
        f.ctx.shared.candidate_pr = None
        f.add_issue(34, 'ready')

    def run_selection_and_claim(self):
        f = self.fixture
        with patch.object(shared_steps, '_register_environment'):
            outcome = shared_steps.shared_select(f.ctx, {})
        if outcome != 'issue':
            return outcome
        self.assertEqual(shared_steps.shared_pick_issue(f.ctx, {}), 'picked')
        return shared_steps.shared_claim(f.ctx, {})

    def test_rate_limit_recovers_through_selection_and_claim_with_bound_branch(self):
        f = self.fixture
        self.assertEqual(self.run_selection_and_claim(), 'issue_acquired')
        args = f.authority.acquire.call_args.kwargs
        self.assertTrue(args['wake_condition_satisfied'])
        self.assertEqual(args['expected_oid'], 'parked-oid')
        self.assertEqual(args['owned_branch_ref'], 'refs/heads/fix/issue-34-fixture')

    def test_non_rate_limit_branch_conflict_stays_parked(self):
        self.parked.record.park_reason = 'issue branch is not bound to the current claim'
        self.assertEqual(self.run_selection_and_claim(), 'none')
        self.fixture.authority.acquire.assert_not_called()

    def test_provider_unavailable_and_active_owner_stay_parked(self):
        f = self.fixture
        f.pc.gh_json.side_effect = RuntimeError('still limited')
        self.assertEqual(self.run_selection_and_claim(), 'none')
        f.pc.gh_json.side_effect = None
        self.parked.record.lifecycle = ClaimLifecycle.WORKING
        self.assertEqual(self.run_selection_and_claim(), 'none')
        f.authority.acquire.assert_not_called()

    def test_reconciliation_refuses_an_unbound_existing_branch(self):
        f = self.fixture
        self.assertEqual(self.run_selection_and_claim(), 'issue_acquired')
        claimed = f.authority.acquire.return_value
        claimed.record.owned_branch_ref = self.parked.record.owned_branch_ref
        f.ctx.shared.owner = SimpleNamespace(kind='issue', number=34, snapshot=claimed)
        f.ctx.shared.verified = True
        f.pc.shared_existing_issue_pr = Mock(return_value=None)
        f.pc.CHECKOUT = f.root
        f.pc.sh = Mock(return_value=SimpleNamespace(
            stdout='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa refs/heads/other/issue-34-foreign\n'
        ))
        self.assertEqual(shared_steps.shared_reconcile(f.ctx, {}), 'unknown')
        self.assertIn('not bound', f.ctx.why)

    def test_incompatible_checkpoint_remains_parked(self):
        self.parked.record.checkpoint_oid = 'checkpoint'
        with patch.object(shared_steps, '_read_remote_checkpoint', side_effect=RuntimeError('incompatible')):
            self.assertEqual(self.run_selection_and_claim(), 'none')
        self.fixture.authority.acquire.assert_not_called()

    def test_pending_effect_and_unresolved_handoff_remain_parked(self):
        for field in ('pending_effect', 'handoff_status'):
            with self.subTest(field=field):
                setattr(self.parked.record, field, 'pending')
                self.assertEqual(self.run_selection_and_claim(), 'none')
                setattr(self.parked.record, field, None)
        self.fixture.authority.acquire.assert_not_called()

    def test_claim_changed_between_selection_and_claim_cannot_wake(self):
        f = self.fixture
        with patch.object(shared_steps, '_register_environment'):
            self.assertEqual(shared_steps.shared_select(f.ctx, {}), 'issue')
        self.assertEqual(shared_steps.shared_pick_issue(f.ctx, {}), 'picked')
        changed = SimpleNamespace(record=self.parked.record, oid='other-oid')
        f.authority.read.side_effect = lambda resource: changed
        f.authority.acquire.side_effect = RuntimeError('claim changed')
        self.assertEqual(shared_steps.shared_claim(f.ctx, {}), 'error')
        self.assertFalse(f.authority.acquire.call_args.kwargs['wake_condition_satisfied'])


if __name__ == '__main__':
    unittest.main()
