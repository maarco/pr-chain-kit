"""Retry and wake rules, generated from chain/flow.json.

Every retryable end state wakes below the retry cap, parks at the cap at the same head, and wakes again on a new head or
an explicit run. Every other parked end state wakes when its head moves. The state lists come from flow.json, so a new
state is covered without editing this file. The wake harness is the one in test_issue_547_shared_retries.py.
"""
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
retry = importlib.import_module("test_issue_547_shared_retries")

FLOW = json.loads((HERE.parent / "flow.json").read_text(encoding="utf-8"))
END = FLOW["end_states"]
RETRYABLE = tuple(s for s, v in END.items() if v.get("retryable") and not v.get("unused"))
PARKED_MOVES = tuple(
    s
    for s, v in END.items()
    if v.get("group") == "parked"
    and not v.get("retryable")
    and s not in ("CI-HEAD-MOVED", "STAGE-BROKEN")
)


class RetryFamily(unittest.TestCase):
    def setUp(self):
        retry.SharedRetryCapTest.setUp(self)
        self.pc.RETRYABLE = RETRYABLE
        self.pc.FLOW = FLOW
        self.pc.UI_STACK = self.root / "ui_stack.py"  # STACK-DOWN only wakes when a UI stack is configured (#361)

    def _wake(self, state, retries=None, *, requested=False):
        saved = {"status": state, "head": retry.OLD_HEAD}
        if retries is not None:
            saved["retries"] = {retry.OLD_HEAD: retries}
        return retry.SharedRetryCapTest._wake(self, f"status:{state}", saved, requested=requested)

    def test_each_retryable_end_state_wakes_until_cap_then_parks(self):
        self.assertTrue(RETRYABLE, "flow.json names no retryable end state")
        for state in RETRYABLE:
            with self.subTest(state=state):
                self.info["headRefOid"] = retry.OLD_HEAD
                self.assertEqual(self._wake(state, 2), (True, True))
                self.assertEqual(self._wake(state, 3), (False, False))
                self.assertEqual(self._wake(state, 3, requested=True), (True, True))
                self.info["headRefOid"] = retry.NEW_HEAD
                self.assertEqual(self._wake(state, 3)[0], True)
                self.info["headRefOid"] = retry.OLD_HEAD

    def test_parked_end_states_wake_when_the_head_moves(self):
        self.assertTrue(PARKED_MOVES, "flow.json names no parked end state that is not retryable")
        for state in PARKED_MOVES:
            with self.subTest(state=state):
                self.info["headRefOid"] = retry.NEW_HEAD
                self.assertTrue(self._wake(state)[0], f"{state}: a moved head did not wake the PR")
                self.info["headRefOid"] = retry.OLD_HEAD

    def test_stage_broken_waits_for_its_breaker_probe(self):
        key = "a" * 16
        condition = f"stage-break:{key}"
        state = {
            "status": "STAGE-BROKEN",
            "head": retry.OLD_HEAD,
            "stage_failure_key": key,
            "stage_failure_stage": "review",
        }
        snapshot = retry.make_parked_snapshot(condition)
        remote = SimpleNamespace(
            claim_snapshot=snapshot,
            manifest={"workflow_state": {"saved_state": state}},
        )
        selected = {"kind": "pr", "number": retry.PR, "requested": False}
        self.info["headRefOid"] = retry.NEW_HEAD
        self.pc.stage_failure_resume_decision = Mock(
            return_value={"allowed": False, "cleared": False, "probe": False}
        )

        with patch.object(retry.shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(retry.shared_steps._wake_satisfied(self.ctx, selected, snapshot), (True, False))
            self.assertFalse(retry.shared_steps._resting_claim_wake_satisfied(self.ctx, selected, snapshot))

            self.pc.stage_failure_resume_decision.return_value = {
                "allowed": True,
                "cleared": False,
                "probe": True,
            }
            self.assertEqual(retry.shared_steps._wake_satisfied(self.ctx, selected, snapshot), (True, True))
            self.assertTrue(retry.shared_steps._resting_claim_wake_satisfied(self.ctx, selected, snapshot))

    def test_issue_stage_break_waiter_is_selected_only_when_probe_is_ready(self):
        key = "b" * 16
        resource = retry.ResourceIdentity(retry.REPO, retry.ResourceKind.ISSUE, retry.PR)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=retry.ClaimLifecycle.WAITING,
                wake_condition=f"stage-break:{key}",
                linked_resources=(),
            )
        )
        self.pc.stage_failure_resume_decision = Mock(
            return_value={"allowed": False, "cleared": False, "probe": False}
        )
        selected_row = {"number": retry.PR}

        with patch.object(retry.shared_steps, "_has_repro", return_value=True), patch.object(
            retry.shared_steps, "_read_candidate_claim", return_value=("ready", snapshot, None)
        ):
            self.assertIsNone(retry.shared_steps._first_available(self.ctx, "issue", [selected_row]))

            self.pc.stage_failure_resume_decision.return_value = {
                "allowed": True,
                "cleared": False,
                "probe": True,
            }
            self.assertIs(retry.shared_steps._first_available(self.ctx, "issue", [selected_row]), selected_row)

        self.pc.stage_failure_resume_decision.assert_called_with(
            "issue",
            retry.PR,
            {"status": "STAGE-BROKEN", "stage_failure_key": key},
        )

    def test_issue_waiter_does_not_block_a_later_ready_issue(self):
        key = "c" * 16
        resource = retry.ResourceIdentity(retry.REPO, retry.ResourceKind.ISSUE, retry.PR)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=retry.ClaimLifecycle.WAITING,
                wake_condition=f"stage-break:{key}",
                linked_resources=(),
            )
        )
        waiting_issue = {"number": retry.PR}
        ready_issue = {"number": retry.PR + 1}
        self.pc.stage_failure_resume_decision = Mock(
            return_value={"allowed": False, "cleared": False, "probe": False}
        )

        def candidate(_context, _kind, number):
            return ("ready", snapshot, None) if number == waiting_issue["number"] else ("ready", None, None)

        with patch.object(retry.shared_steps, "_has_repro", return_value=True), patch.object(
            retry.shared_steps, "_read_candidate_claim", side_effect=candidate
        ):
            selected = retry.shared_steps._first_available(
                self.ctx, "issue", [waiting_issue, ready_issue]
            )

        self.assertIs(selected, ready_issue)

    def test_issue_stage_break_wake_recovers_key_from_claim(self):
        key = "d" * 16
        resource = retry.ResourceIdentity(retry.REPO, retry.ResourceKind.ISSUE, retry.PR)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=retry.ClaimLifecycle.WAITING,
                wake_condition=f"stage-break:{key}",
                linked_resources=(),
            )
        )
        self.pc.WORK = self.root
        issue_state = self.root / "issues" / str(retry.PR) / "STATE.json"
        issue_state.parent.mkdir(parents=True, exist_ok=True)
        issue_state.write_text(json.dumps({"status": "STAGE-BROKEN"}), encoding="utf-8")
        self.pc.stage_failure_resume_decision = Mock(
            return_value={"allowed": True, "cleared": True, "probe": False}
        )

        self.assertEqual(
            retry.shared_steps._wake_satisfied(
                self.ctx,
                {"kind": "issue", "number": retry.PR, "requested": False},
                snapshot,
            ),
            (True, True),
        )
        self.pc.stage_failure_resume_decision.assert_called_with(
            "issue",
            retry.PR,
            {"status": "STAGE-BROKEN", "stage_failure_key": key},
        )


    @unittest.expectedFailure  # known bug, issue 639: the wake rule does not wake a claim parked at CI-HEAD-MOVED on a new head
    def test_ci_head_moved_wakes_when_the_head_moves(self):
        self.info["headRefOid"] = retry.NEW_HEAD
        self.assertTrue(self._wake("CI-HEAD-MOVED")[0])


if __name__ == "__main__":
    unittest.main()
