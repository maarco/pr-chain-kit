"""Resume wake policy for PRs whose checkpoint lives only on the remote."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
from shared_authority import ClaimLifecycle, ClaimRecord, RefStoreError, ResourceIdentity, ResourceKind

REPO = "sample/example"
PR = 41
OLD_HEAD = "a" * 40
NEW_HEAD = "b" * 40
PARKED_AT = "2026-12-14T10:00:00Z"
UPDATED_AT = "2026-12-14T10:01:00Z"


def parked_snapshot(
    *, oid="parked-oid", head=OLD_HEAD, land_tries=None, wake_updated_at=PARKED_AT
):
    resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
    record = SimpleNamespace(
        resource=resource,
        lifecycle=ClaimLifecycle.WAITING,
        generation="parked-generation",
        wake_condition="status:LAND-STOPPED",
        wake_updated_at_utc_ms=(
            int(shared_steps._provider_timestamp(wake_updated_at) * 1000)
            if wake_updated_at is not None
            else None
        ),
        checkpoint_oid="checkpoint-oid",
        pending_effect=None,
    )
    snapshot = SimpleNamespace(record=record, oid=oid)
    saved_state = {"status": "LAND-STOPPED", "head": head}
    if land_tries is not None:
        saved_state["land_tries"] = land_tries
    return snapshot, saved_state


class SharedWakeResumeTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.state_path = self.root / "prs" / str(PR) / "STATE.json"
        self.info = {
            "number": PR,
            "state": "OPEN",
            "headRefOid": OLD_HEAD,
            "updatedAt": UPDATED_AT,
        }
        self.pc = SimpleNamespace(
            LAND_TRIES=3,
            branch_head=lambda info: info["headRefOid"],
            pr_info=Mock(side_effect=lambda _number, **_kwargs: dict(self.info)),
            pr_updated=Mock(return_value=1_797_266_460),
            state_path=lambda _number: self.state_path,
        )
        self.ctx = SimpleNamespace(
            pc=self.pc,
            shared=SimpleNamespace(),
            external_entry="resume",
            external_context={},
        )

    def test_unreadable_checkpoint_ref_keeps_released_claim_unavailable(self):
        resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                checkpoint_ref="refs/heads/pr-chain-staging/pr-41/generation/run",
                checkpoint_oid="a" * 40,
                checkpoint_operation_id="operation",
            ),
            oid="claim",
        )
        authority = SimpleNamespace(
            store=SimpleNamespace(
                repo_path=self.root,
                read_checkpoint_ref_oid=Mock(side_effect=RefStoreError("remote unavailable"))
            ),
            read=Mock(return_value=snapshot),
        )
        self.ctx.shared.authority = authority
        self.ctx.shared.workflow = {}
        self.pc.log = Mock()

        self.assertFalse(shared_steps._can_restore_claim(self.ctx, snapshot))
        self.assertIn("remote unavailable", self.ctx.why)
        self.pc.log.assert_called_once()

    def test_missing_capability_park_saves_its_configuration_version(self):
        owner = SimpleNamespace(
            kind="pr",
            number=PR,
            resource=ResourceIdentity(REPO, ResourceKind.PR, PR),
            generation="needs-person-generation",
            run_id="needs-person-run",
            authority=SimpleNamespace(verify=Mock(return_value=True), release=Mock()),
            supervisor=None,
        )
        pc = SimpleNamespace(
            DRY=False,
            log=Mock(),
            set_state=Mock(),
            ledger=Mock(),
            set_shared_owner=Mock(),
        )
        ctx = SimpleNamespace(
            pc=pc,
            shared=SimpleNamespace(owner=owner, config={}, verified=True),
            a=SimpleNamespace(escalate_model=None),
            why="no escalation agent is set up",
            node="agent_fix",
        )

        with patch.object(shared_steps, "_visibility", return_value=True):
            result = shared_steps.finish(
                ctx, "NEEDS-PERSON", {"group": "stopped", "means": "wait"}
            )

        state = pc.set_state.call_args.kwargs
        self.assertEqual(result, "NEEDS-PERSON")
        self.assertRegex(state["needs_person_config_version"], r"^[0-9a-f]{64}$")

    def test_failed_finalization_starts_stale_observation_immediately(self):
        resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
        events = []

        def fail_release(*_args, **_kwargs):
            events.append("release")
            raise RuntimeError("temporary finalization failure")

        def observe_staleness(observed_resource):
            events.append("observe")
            self.assertEqual(observed_resource, resource)

        authority = SimpleNamespace(
            verify=Mock(return_value=True),
            release=fail_release,
            observe_staleness=observe_staleness,
        )
        owner = SimpleNamespace(
            kind="pr",
            number=PR,
            resource=resource,
            generation="failed-generation",
            run_id="failed-run",
            authority=authority,
            supervisor=None,
        )
        pc = SimpleNamespace(DRY=False, log=Mock(), set_state=Mock(), ledger=Mock())
        ctx = SimpleNamespace(
            pc=pc,
            shared=SimpleNamespace(owner=owner, config={}, verified=True),
            why="needs a person",
            node="agent_fix",
        )

        with patch.object(shared_steps, "_visibility", return_value=True), patch.object(
            shared_steps, "_deactivate"
        ):
            result = shared_steps.finish(
                ctx, "NEEDS-PERSON", {"group": "stopped", "means": "wait"}
            )

        self.assertEqual(result, "RECOVERY-RETRY")
        self.assertEqual(events, ["release", "observe"])

    def test_configuration_park_waits_for_a_change_then_wakes(self):
        snapshot, saved_state = parked_snapshot()
        reason = "no escalation agent is set up"
        snapshot.record.wake_condition = "status:NEEDS-PERSON"
        snapshot.record.park_reason = reason
        saved_state.update(status="NEEDS-PERSON", why=reason)
        self.ctx.shared.config = {}
        self.ctx.a = SimpleNamespace(escalate_model=None)
        saved_state["needs_person_config_version"] = (
            shared_steps._needs_person_configuration_version(self.ctx)
        )
        remote = self.remote_checkpoint(snapshot, saved_state)
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(
                shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                (True, False),
            )
            self.ctx.a.escalate_model = "configured-model"
            self.assertEqual(
                shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                (True, True),
            )

    def test_configuration_park_wakes_when_chain_version_changes(self):
        snapshot, saved_state = parked_snapshot()
        reason = "no escalation agent is set up"
        snapshot.record.wake_condition = "status:NEEDS-PERSON"
        snapshot.record.park_reason = reason
        saved_state.update(status="NEEDS-PERSON", why=reason)
        self.ctx.shared.config = {}
        self.ctx.a = SimpleNamespace(escalate_model=None)
        selected = {"kind": "pr", "number": PR, "requested": False}

        package = SimpleNamespace(__version__="1.2.3")
        with patch.dict(sys.modules, {"pr_chain_kit": package}):
            saved_state["needs_person_config_version"] = (
                shared_steps._needs_person_configuration_version(self.ctx)
            )
            remote = self.remote_checkpoint(snapshot, saved_state)
            with patch.object(
                shared_steps, "_read_remote_checkpoint", return_value=remote
            ):
                self.assertEqual(
                    shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                    (True, False),
                )
                with patch.object(package, "__version__", "1.2.4"):
                    self.assertEqual(
                        shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                        (True, True),
                    )

    def test_configuration_park_wakes_when_allowed_provider_credential_appears(self):
        snapshot, saved_state = parked_snapshot()
        reason = "provider auth unavailable for Codex"
        snapshot.record.wake_condition = "status:NEEDS-PERSON"
        snapshot.record.park_reason = reason
        saved_state.update(status="NEEDS-PERSON", why=reason)
        self.ctx.shared.config = {}
        self.ctx.a = SimpleNamespace(escalate_model="configured-model")
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            saved_state["needs_person_config_version"] = (
                shared_steps._needs_person_configuration_version(self.ctx)
            )
            remote = self.remote_checkpoint(snapshot, saved_state)
            with patch.object(
                shared_steps, "_read_remote_checkpoint", return_value=remote
            ):
                self.assertEqual(
                    shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                    (True, False),
                )
                os.environ["OPENAI_API_KEY"] = "test-only-credential"
                self.assertEqual(
                    shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                    (True, True),
                )

    def test_configuration_park_wakes_when_provider_credential_is_replaced(self):
        snapshot, saved_state = parked_snapshot()
        reason = "provider auth unavailable for Codex"
        snapshot.record.wake_condition = "status:NEEDS-PERSON"
        snapshot.record.park_reason = reason
        saved_state.update(status="NEEDS-PERSON", why=reason)
        self.ctx.shared.config = {}
        self.ctx.a = SimpleNamespace(escalate_model="configured-model")
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.dict(os.environ, {"OPENAI_API_KEY": "old-invalid-credential"}, clear=False):
            saved_state["needs_person_config_version"] = (
                shared_steps._needs_person_configuration_version(self.ctx)
            )
            remote = self.remote_checkpoint(snapshot, saved_state)
            with patch.object(
                shared_steps, "_read_remote_checkpoint", return_value=remote
            ):
                self.assertEqual(
                    shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                    (True, False),
                )
                os.environ["OPENAI_API_KEY"] = "new-valid-credential"
                self.assertEqual(
                    shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                    (True, True),
                )

    def test_configuration_park_fingerprint_survives_checkpoint_restore(self):
        snapshot, _saved_state = parked_snapshot()
        reason = "no escalation agent is set up"
        snapshot.record.wake_condition = "status:NEEDS-PERSON"
        snapshot.record.park_reason = reason
        self.ctx.pr = PR
        self.ctx.shared.owner = SimpleNamespace(kind="pr")
        self.ctx.shared.config = {}
        self.ctx.a = SimpleNamespace(escalate_model=None)
        version = shared_steps._needs_person_configuration_version(self.ctx)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(
                {
                    "status": "NEEDS-PERSON",
                    "why": reason,
                    "needs_person_config_version": version,
                }
            )
        )

        saved_state = shared_steps._safe_saved_state(self.ctx)
        remote = self.remote_checkpoint(snapshot, saved_state)
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(
                shared_steps._wake_satisfied(self.ctx, selected, snapshot),
                (True, False),
            )

    def remote_checkpoint(self, snapshot, saved_state):
        return SimpleNamespace(
            claim_snapshot=snapshot,
            manifest={
                "workflow_state": {
                    "saved_state": saved_state,
                }
            },
        )

    def set_land_checks(self, rollup):
        self.pc.CHECKS = ("required",)
        self.pc.kit = SimpleNamespace(
            PASSING_RESULTS=("SUCCESS", "SKIPPED", "NEUTRAL"),
            check_results=lambda rows: {
                row.get("name") or row.get("context"): row.get("conclusion") or row.get("state")
                for row in rows or ()
            },
        )
        self.pc.pr_checks = Mock(
            return_value={"headRefOid": OLD_HEAD, "statusCheckRollup": rollup}
        )

    def resume_select(self, satisfied, *, requested=False):
        """shared_select in a resume pass for a PR whose claim is parked on a person's approval."""
        parked, _saved_state = parked_snapshot()
        parked.record.wake_condition = "status:AWAIT-HUMAN"
        selected = {"kind": "pr", "number": PR, "requested": requested}
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.DRY = False
        self.ctx.shared.pr_snapshot = parked
        wake = Mock(return_value=(True, satisfied))
        with (
            patch.object(shared_steps, "_register_environment"),
            patch.object(shared_steps, "_choose", return_value=selected),
            patch.object(shared_steps, "_route_candidate", return_value="ready"),
            patch.object(shared_steps, "_wake_satisfied", wake),
        ):
            return shared_steps.shared_select(self.ctx, {}), wake

    def test_resume_leaves_a_park_whose_wake_is_not_due_without_a_claim_error(self):
        """#574: a PR waiting on a person is not a failed claim on every resume pass."""
        route, wake = self.resume_select(False)
        self.assertEqual(route, "build_disabled")
        wake.assert_called_once()
        self.assertIn("AWAIT-HUMAN", self.ctx.why)
        self.assertEqual(self.resume_select(True)[0], "pr")
        route, wake = self.resume_select(False, requested=True)
        self.assertEqual(route, "pr")
        wake.assert_not_called()

    def test_resume_reuses_satisfied_wake_result_for_claim(self):
        parked, _saved_state = parked_snapshot()
        parked.record.wake_condition = "status:AWAIT-HUMAN"
        selected = {"kind": "pr", "number": PR, "requested": False}
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.DRY = False
        self.pc.CFG = SimpleNamespace(branch="main")
        self.info.update(
            {
                "author": {"login": "owner"},
                "baseRefName": "main",
                "isCrossRepository": False,
                "headRefName": "topic",
            }
        )
        self.pc.is_our_author = Mock(return_value=True)
        authority = Mock()
        authority.acquire.return_value = parked
        wake = Mock(return_value=(True, True))
        with (
            patch.object(shared_steps, "_register_environment"),
            patch.object(shared_steps, "_choose", return_value=selected),
            patch.object(
                shared_steps,
                "_read_candidate_claim",
                return_value=("ready", parked, parked.record.resource),
            ),
            patch.object(shared_steps, "_wake_satisfied", wake),
            patch.object(shared_steps, "_authority", return_value=authority),
            patch.object(shared_steps, "_run_identity", return_value=("env", "run")),
        ):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "pr_acquired")
        wake.assert_called_once()

    def select_waiting_human_gate(self, current_head):
        parked, saved_state = parked_snapshot()
        parked.record.wake_condition = "status:AWAIT-HUMAN"
        saved_state.update(status="AWAIT-HUMAN", gate_head=OLD_HEAD, gate_at="gate-time")
        remote = self.remote_checkpoint(parked, saved_state)
        self.info["headRefOid"] = current_head
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.DRY = False
        self.pc.human_signal = Mock(return_value=("none", None))
        self.ctx.external_entry = "resume"
        self.ctx.pr = PR
        self.ctx.info = dict(self.info)
        self.ctx.counts = {"rounds": 4}  # what the run before the approval used up
        self.ctx.shared = SimpleNamespace(
            pr_snapshot=parked,
            verified=True,
            owner=SimpleNamespace(kind="pr"),
            restored_state={"saved_state": saved_state},
        )
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(saved_state), encoding="utf-8")
        selected = {"kind": "pr", "number": PR, "requested": False}

        with (
            patch.object(shared_steps, "_register_environment"),
            patch.object(shared_steps, "_choose", return_value=selected),
            patch.object(shared_steps, "_route_candidate", return_value="ready"),
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote),
        ):
            route = shared_steps.shared_select(self.ctx, {})
        return route

    def test_resume_intake_restarts_human_gate_on_changed_head(self):
        route = self.select_waiting_human_gate(NEW_HEAD)

        self.assertEqual(route, "pr")
        self.pc.fetch, self.pc.main_only_move = lambda info: None, lambda old, new: False
        self.assertEqual(shared_steps.shared_resume_dispatch(self.ctx, {}), "new_pr")
        self.assertEqual(self.ctx.head, NEW_HEAD)
        self.assertEqual(self.ctx.counts, {})  # new code gets its own rounds (#804)
        self.assertIn("restarting review on the current head", self.ctx.why)

    def test_resume_intake_keeps_human_gate_parked_on_same_head(self):
        route = self.select_waiting_human_gate(OLD_HEAD)

        self.assertEqual(route, "build_disabled")
        self.assertIn("AWAIT-HUMAN", self.ctx.why)

    def test_checkpointless_issue_wake_does_not_require_checkpoint_service(self):
        resource = ResourceIdentity(REPO, ResourceKind.ISSUE, 34)
        snapshot = SimpleNamespace(
            oid="issue-claim",
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation="issue-generation",
                wake_condition="status:BUILD-FAILED",
                pending_effect=None,
                checkpoint_oid=None,
            ),
        )
        self.ctx.external_entry = "issue"
        self.ctx.shared.authority = SimpleNamespace(read=Mock(return_value=snapshot))

        with patch.dict(sys.modules, {"shared_checkpoint": None}):
            result = shared_steps._wake_satisfied(
                self.ctx,
                {"kind": "issue", "number": 34, "requested": True},
                snapshot,
            )

        self.assertEqual(result, (True, True))

    def test_local_saved_state_read_error_is_logged(self):
        resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
        snapshot = SimpleNamespace(
            oid="parked-claim",
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation="parked-generation",
                wake_condition="status:WAITING-CI",
                pending_effect=None,
            ),
        )
        denied_state = SimpleNamespace(
            exists=lambda: True,
            read_text=Mock(side_effect=PermissionError("permission denied")),
        )
        self.pc.state_path = Mock(return_value=denied_state)
        self.pc.log = Mock()

        with (
            patch.object(shared_steps, "_limit_park", return_value=False),
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=None),
        ):
            result = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR}, snapshot
            )

        self.assertEqual(result, (True, False))
        self.pc.log.assert_called_once()
        self.assertIn("permission denied", self.pc.log.call_args.args[0])

    def test_human_signal_read_error_is_logged_after_candidate_approval(self):
        state = {
            "status": "AWAIT-HUMAN",
            "gate_head": OLD_HEAD,
            "gate_at": "2026-12-14T10:00:00Z",
        }
        self.state_path.parent.mkdir(parents=True)
        self.state_path.write_text(json.dumps(state))
        self.ctx.external_entry = "auto"
        self.ctx.shared.approved_prs = set()
        self.pc.HUMAN_LABEL = "human-approved"
        self.pc.log = Mock()
        self.pc.human_signal = Mock(return_value=("approved", "2026-12-14T10:01:00Z"))
        selected = {
            "kind": "pr",
            "number": PR,
            "pr": {"number": PR, "headRefOid": OLD_HEAD, "labels": [{"name": "human-approved"}]},
        }
        self.assertTrue(shared_steps._approved_here(self.ctx, selected["pr"]))
        self.pc.human_signal = Mock(side_effect=TimeoutError("review API timeout"))
        snapshot = SimpleNamespace(
            oid="parked-claim",
            record=SimpleNamespace(
                resource=ResourceIdentity(REPO, ResourceKind.PR, PR),
                lifecycle=ClaimLifecycle.WAITING,
                generation="parked-generation",
                wake_condition="status:AWAIT-HUMAN",
                pending_effect=None,
            ),
        )

        with (
            patch.object(shared_steps, "_limit_park", return_value=False),
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=None),
            patch.object(shared_steps, "claim_status_mismatch", return_value=None),
            patch.object(shared_steps, "_clear_checkpoint_mismatch_reason"),
            patch.object(shared_steps, "_machine_park_wakes", return_value=None),
        ):
            self.assertFalse(shared_steps._resting_claim_wake_satisfied(self.ctx, selected, snapshot))

        self.pc.log.assert_called_once()
        self.assertIn("review API timeout", self.pc.log.call_args.args[0])

    def recovery_retry_snapshot(self):
        parked, saved_state = parked_snapshot()
        parked.record.wake_condition = "status:RECOVERY-RETRY"
        saved_state["status"] = "RECOVERY-RETRY"
        return parked, saved_state

    def test_recovery_retry_stays_parked_on_unchanged_head_during_loop_pass(self):
        parked, saved_state = self.recovery_retry_snapshot()
        remote = self.remote_checkpoint(parked, saved_state)
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(
                shared_steps._wake_satisfied(self.ctx, selected, parked), (True, False)
            )

    def test_recovery_retry_wakes_for_explicit_start(self):
        parked, saved_state = self.recovery_retry_snapshot()
        remote = self.remote_checkpoint(parked, saved_state)
        selected = {"kind": "pr", "number": PR, "requested": True}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(
                shared_steps._wake_satisfied(self.ctx, selected, parked), (True, True)
            )

    def test_recovery_retry_wakes_changed_head_for_fresh_review(self):
        parked, saved_state = self.recovery_retry_snapshot()
        remote = self.remote_checkpoint(parked, saved_state)
        self.info["headRefOid"] = NEW_HEAD
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(
                shared_steps._wake_satisfied(self.ctx, selected, parked), (True, True)
            )

    def wake(self, condition, reason, *, requested=False, saved="running"):
        """_wake_satisfied for a PR whose claim is parked; its checkpoint can predate the park."""
        parked, saved_state = parked_snapshot()
        parked.record.wake_condition = f"status:{condition}"
        parked.record.park_reason = reason
        saved_state["status"] = saved
        self.pc.RETRYABLE = ("NO-VERDICT", "ERROR")
        self.pc.LIMIT_WHY = re.compile(r"GitHub rate limit: paused", re.IGNORECASE)
        selected = {"kind": "pr", "number": PR, "requested": requested}
        remote = self.remote_checkpoint(parked, saved_state)
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            resting = shared_steps._resting_claim_wake_satisfied(self.ctx, selected, parked)
            return shared_steps._wake_satisfied(self.ctx, selected, parked)[1], resting

    def test_rate_limit_park_wakes_by_itself_once_github_answers(self):
        """#546: the account's limit stopped the step, not the PR."""
        limit = "shared workflow step review stopped: GitHub rate limit: paused until 02:57:39 (graphql, secondary)"
        for saved in ("running", "RECOVERY-RETRY"):
            self.assertTrue(self.wake("RECOVERY-RETRY", limit, saved=saved)[0], saved)
        self.assertFalse(self.wake("RECOVERY-RETRY", "saved state is unknown")[0])
        self.assertFalse(self.wake("AWAIT-HUMAN", limit)[0])
        self.pc.pr_info.side_effect = RuntimeError("GitHub rate limit: paused until 03:10:00 (graphql, secondary)")
        self.assertFalse(self.wake("RECOVERY-RETRY", limit)[0])

    def test_saved_hold_outlives_a_machine_park(self):
        """#546: a start by number or a past rate limit must not restart work a person or a policy holds."""
        limit = "GitHub rate limit: paused until 02:57:39 (graphql, secondary)"
        self.pc.human_signal = lambda *_args: ("none", None)
        for saved in ("POLICY-HOLD", "NEEDS-PERSON", "AWAIT-HUMAN", "STUCK"):
            for requested in (False, True):
                for condition, reason in (("RECOVERY-RETRY", "unknown state"), ("RECOVERY-RETRY", limit), ("NO-VERDICT", "")):
                    with self.subTest(saved=saved, requested=requested, condition=condition, reason=reason):
                        self.assertFalse(self.wake(condition, reason, requested=requested, saved=saved)[0])

    def test_no_verdict_park_ignores_an_older_saved_status(self):
        """#546: an expired RESTING or a settled CI wait in an older checkpoint is not a retry at the same head."""
        for saved in ("RESTING", "WAITING-CI", "READY", "BATCH-READY"):
            self.pc.CFG = SimpleNamespace(land_mode="pr")
            self.pc.ci_pending = lambda *_args: False
            self.assertEqual(self.wake("NO-VERDICT", "no PASS/FAIL line", saved=saved), (False, False), saved)

    def test_rate_limit_park_is_found_on_a_fresh_host(self):
        """#546: the checkpoint of a run the limit stopped still says running."""
        for condition, reason, saved, found in (
            ("RECOVERY-RETRY", "GitHub rate limit: paused until 02:57:39 (graphql, secondary)", "running", True),
            ("RECOVERY-RETRY", "GitHub rate limit: paused until 02:57:39 (graphql, secondary)", "POLICY-HOLD", False),
            ("RECOVERY-RETRY", "unknown state", "running", False),
            ("NO-VERDICT", "no PASS/FAIL line", "running", False),
        ):
            with self.subTest(condition=condition, reason=reason, saved=saved):
                parked, saved_state = parked_snapshot()
                parked.record.wake_condition, parked.record.park_reason = f"status:{condition}", reason
                saved_state["status"] = saved
                self.pc.RESUME_OWNED, self.pc.CFG = (), SimpleNamespace(branch="main")
                self.pc.LIMIT_WHY = re.compile(r"GitHub rate limit: paused", re.IGNORECASE)
                self.pc.is_our_author, self.pc.exclusion = (lambda author: True), (lambda *_args: None)
                pr = {"number": PR, "author": {"login": "owner"}, "baseRefName": "main", "headRefName": "feature"}
                with (
                    patch.object(shared_steps, "_authority", return_value=SimpleNamespace(read=Mock(return_value=parked))),
                    patch.object(shared_steps, "_open_prs", return_value=[pr]),
                    patch.object(shared_steps, "_resource", return_value=ResourceIdentity(REPO, ResourceKind.PR, PR)),
                    patch.object(shared_steps, "_read_remote_checkpoint",
                                 return_value=self.remote_checkpoint(parked, saved_state)),
                ):
                    self.assertEqual(shared_steps.remote_resume_candidates(self.ctx),
                                     [(PR, saved_state)] if found else [])

    def test_no_verdict_park_wakes_for_explicit_start_or_changed_head_only(self):
        """#546: NO-VERDICT and its siblings had no wake path."""
        self.assertEqual(self.wake("NO-VERDICT", "no PASS/FAIL line"), (False, False))
        self.assertTrue(self.wake("NO-VERDICT", "no PASS/FAIL line", requested=True)[0])
        self.assertFalse(self.wake("POLICY-HOLD", "owner decides", requested=True)[0])
        self.info["headRefOid"] = NEW_HEAD
        self.assertEqual(self.wake("NO-VERDICT", "no PASS/FAIL line"), (True, True))
        self.assertEqual(self.wake("POLICY-HOLD", "owner decides"), (False, False))

    def test_recovery_retry_checkpoint_is_in_remote_resume_scan(self):
        parked, saved_state = self.recovery_retry_snapshot()
        remote = self.remote_checkpoint(parked, saved_state)
        self.pc.RESUME_OWNED = ()
        self.pc.CFG = SimpleNamespace(branch="main")
        self.pc.is_our_author = lambda author: author == "owner"
        self.pc.exclusion = lambda *_args: None
        authority = SimpleNamespace(read=lambda _resource: parked)
        pr = {
            "number": PR,
            "author": {"login": "owner"},
            "baseRefName": "main",
            "headRefName": "feature",
        }

        with (
            patch.object(shared_steps, "_authority", return_value=authority),
            patch.object(shared_steps, "_open_prs", return_value=[pr]),
            patch.object(
                shared_steps,
                "_resource",
                return_value=ResourceIdentity(REPO, ResourceKind.PR, PR),
            ),
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote),
        ):
            self.assertEqual(
                shared_steps.remote_resume_candidates(self.ctx), [(PR, saved_state)]
            )

    def test_waiting_ci_wakes_when_pr_head_changes(self):
        parked, saved_state = parked_snapshot()
        parked.record.wake_condition = "status:WAITING-CI"
        saved_state.update(status="WAITING-CI", ci_wait="review", ci_settled=False)
        remote = self.remote_checkpoint(parked, saved_state)
        self.pc.ci_pending = Mock(return_value=True)
        selected = {"kind": "pr", "number": PR, "requested": False}
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, parked), (True, False))
            self.info["headRefOid"] = NEW_HEAD
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, parked), (True, True))
            self.pc.pr_info.side_effect = RuntimeError("GitHub unavailable")
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, parked), (True, False))

    def test_review_ci_pending_does_not_rewake_from_stale_gate_head(self):
        parked, saved_state = parked_snapshot()
        parked.record.wake_condition = "status:WAITING-CI"
        saved_state.update(
            status="WAITING-CI",
            ci_wait="review",
            ci_settled=False,
            gate_head=OLD_HEAD,
        )
        self.info["headRefOid"] = NEW_HEAD
        self.pc.ci_pending = Mock(return_value=True)
        remote = self.remote_checkpoint(parked, saved_state)
        selected = {"kind": "pr", "number": PR, "requested": False}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, parked), (True, True))
            saved_state["head"] = NEW_HEAD
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, parked), (True, False))

        self.pc.ci_pending.assert_called_once_with(PR, NEW_HEAD)

    def test_fresh_controller_wakes_remote_land_stopped_after_provider_update(self):
        """The remote checkpoint is sufficient; no controller-local STATE file exists."""
        parked, saved_state = parked_snapshot()
        remote = self.remote_checkpoint(parked, saved_state)

        self.assertFalse(self.state_path.exists())
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertTrue(satisfied)

    def test_historical_remote_land_stopped_wakes_changed_head_for_review(self):
        parked, saved_state = parked_snapshot(wake_updated_at=None)
        remote = self.remote_checkpoint(parked, saved_state)
        self.info["headRefOid"] = NEW_HEAD
        self.info["updatedAt"] = PARKED_AT

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertTrue(satisfied)

    def test_changed_head_requires_both_saved_and_current_heads(self):
        parked, saved_state = parked_snapshot()
        saved_state.pop("head")
        remote = self.remote_checkpoint(parked, saved_state)

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_same_head_update_does_not_bypass_land_retry_cap(self):
        parked, saved_state = parked_snapshot(land_tries={OLD_HEAD: 3})
        remote = self.remote_checkpoint(parked, saved_state)

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_changed_head_escapes_old_head_cap_for_fresh_review(self):
        parked, saved_state = parked_snapshot(land_tries={OLD_HEAD: 3})
        remote = self.remote_checkpoint(parked, saved_state)
        self.info["headRefOid"] = NEW_HEAD

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertTrue(satisfied)

    def test_resume_dispatch_starts_review_for_a_batch_ready_save_without_a_shared_claim(self):
        """#497: the resume pass marks a BATCH-READY save that no shared claim backs; the dispatch then starts a new
        review instead of routing to landing. Without the mark the same save keeps its route."""
        for unapproved, expected in ((True, "new_pr"), (False, "resume_land_try")):
            with self.subTest(unapproved=unapproved):
                self.pc.STOPFILE = SimpleNamespace(exists=lambda: False)
                self.ctx.pr = PR
                self.ctx.info = None
                self.ctx.why = ""
                self.ctx.counts = {}
                self.ctx.external_entry = "resume"
                self.ctx.external_context = {"batch_ready_unapproved": True} if unapproved else {}
                self.ctx.shared = SimpleNamespace(
                    verified=True,
                    owner=SimpleNamespace(kind="pr"),
                    restored_state={
                        "saved_state": {"status": "BATCH-READY", "head": OLD_HEAD, "gate_head": OLD_HEAD},
                        "counts": {},
                    },
                    gate_evidence={},
                )
                self.assertEqual(shared_steps.shared_resume_dispatch(self.ctx, {}), expected)

    def test_resume_dispatch_sends_changed_land_stopped_head_through_review(self):
        self.info["headRefOid"] = NEW_HEAD
        self.pc.STOPFILE = SimpleNamespace(exists=lambda: False)
        self.ctx.pr = PR
        self.ctx.info = None
        self.ctx.why = ""
        self.ctx.counts = {}
        self.ctx.shared = SimpleNamespace(
            verified=True,
            owner=SimpleNamespace(kind="pr"),
            restored_state={
                "saved_state": {
                    "status": "LAND-STOPPED",
                    "head": OLD_HEAD,
                    "gate_head": OLD_HEAD,
                },
                "counts": {},
            },
            gate_evidence={},
        )

        outcome = shared_steps.shared_resume_dispatch(self.ctx, {})

        self.assertEqual(outcome, "new_pr")
        self.assertEqual(self.ctx.prev, {})

    def test_resting_dispatch_resets_per_run_counts_and_keeps_pr_state(self):
        self.pc.STOPFILE = SimpleNamespace(exists=lambda: False)
        self.pc.branch_head = lambda info: info["headRefOid"]
        self.ctx.pr = PR
        self.ctx.info = {"state": "OPEN", "headRefOid": OLD_HEAD}
        self.ctx.why = ""
        self.ctx.counts = {"rounds": 4, "audits": 2}
        self.ctx.shared = SimpleNamespace(
            verified=True,
            owner=SimpleNamespace(kind="pr"),
            restored_state={
                "saved_state": {
                    "status": "RESTING",
                    "head": OLD_HEAD,
                    "rest_total": 6,
                    "rests": {"head": 6},
                    "rest_until": 123,
                    "redesigns": 2,
                },
                "counts": {"rounds": 4, "audits": 2},
            },
            gate_evidence={},
        )

        def set_state(_number, **fields):
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
            state.update(fields)
            self.state_path.write_text(json.dumps(state))

        self.pc.set_state = set_state
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({"status": "running", "head": OLD_HEAD}))

        outcome = shared_steps.shared_resume_dispatch(self.ctx, {})

        self.assertEqual(outcome, "new_pr")
        self.assertEqual(self.ctx.counts, {})
        self.assertEqual(self.ctx.prev["rest_total"], 6)
        self.assertEqual(self.ctx.prev["redesigns"], 2)
        saved = json.loads(self.state_path.read_text())
        self.assertEqual(saved["rests"], {"head": 6})
        self.assertEqual(saved["rest_total"], 6)

    def test_parked_progress_update_does_not_wake_again(self):
        parked, saved_state = parked_snapshot(wake_updated_at=UPDATED_AT)
        remote = self.remote_checkpoint(parked, saved_state)
        self.info["updatedAt"] = UPDATED_AT

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_land_stopped_wakes_when_a_check_finishes_green_without_a_pr_update(self):
        parked, saved_state = parked_snapshot(wake_updated_at=UPDATED_AT)
        remote = self.remote_checkpoint(parked, saved_state)
        self.set_land_checks(
            [
                {
                    "__typename": "CheckRun",
                    "name": "required",
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                    "completedAt": "2026-12-14T10:02:00Z",
                }
            ]
        )

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertTrue(satisfied)
        self.pc.pr_checks.assert_called_once_with(PR)

    def test_land_stopped_check_wake_needs_a_new_check_and_green_required_checks(self):
        cases = (
            (
                "no newer check",
                [
                    {
                        "__typename": "CheckRun",
                        "name": "required",
                        "status": "COMPLETED",
                        "conclusion": "SUCCESS",
                        "completedAt": UPDATED_AT,
                    }
                ],
            ),
            (
                "required check red",
                [
                    {
                        "__typename": "CheckRun",
                        "name": "required",
                        "status": "COMPLETED",
                        "conclusion": "FAILURE",
                        "completedAt": "2026-12-14T10:02:00Z",
                    }
                ],
            ),
            (
                "required check running",
                [
                    {
                        "__typename": "CheckRun",
                        "name": "required",
                        "status": "IN_PROGRESS",
                        "conclusion": None,
                    }
                ],
            ),
        )
        for name, rollup in cases:
            with self.subTest(name=name):
                parked, saved_state = parked_snapshot(wake_updated_at=UPDATED_AT)
                remote = self.remote_checkpoint(parked, saved_state)
                self.set_land_checks(rollup)

                with patch.object(
                    shared_steps, "_read_remote_checkpoint", return_value=remote
                ):
                    allowed, satisfied = shared_steps._wake_satisfied(
                        self.ctx,
                        {"kind": "pr", "number": PR, "requested": False},
                        parked,
                    )

                self.assertTrue(allowed)
                self.assertFalse(satisfied)

    def test_land_stopped_check_wake_respects_the_per_head_landing_limit(self):
        parked, saved_state = parked_snapshot(
            land_tries={OLD_HEAD: 3}, wake_updated_at=UPDATED_AT
        )
        remote = self.remote_checkpoint(parked, saved_state)
        self.set_land_checks(
            [
                {
                    "__typename": "CheckRun",
                    "name": "required",
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                    "completedAt": "2026-12-14T10:02:00Z",
                }
            ]
        )

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertFalse(satisfied)
        self.pc.pr_checks.assert_not_called()

    def test_historical_remote_checkpoint_without_timestamp_fails_closed_for_update(self):
        parked, saved_state = parked_snapshot(wake_updated_at=None)
        remote = self.remote_checkpoint(parked, saved_state)

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_stale_remote_claim_revision_cannot_authorize_wake(self):
        selected_revision, saved_state = parked_snapshot(oid="selected-oid")
        remote_revision, _ = parked_snapshot(oid="newer-oid")
        remote = self.remote_checkpoint(remote_revision, saved_state)

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx,
                {"kind": "pr", "number": PR, "requested": False},
                selected_revision,
            )

        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_local_land_stopped_state_keeps_mtime_compatibility(self):
        self.state_path.parent.mkdir(parents=True)
        self.state_path.write_text(
            json.dumps({"status": "LAND-STOPPED", "head": OLD_HEAD}),
            encoding="utf-8",
        )
        baseline = 1_797_242_400
        os.utime(self.state_path, (baseline, baseline))
        self.info["updatedAt"] = None
        self.pc.pr_updated.return_value = baseline + 1
        parked, _ = parked_snapshot(wake_updated_at=None)

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=None):
            allowed, satisfied = shared_steps._wake_satisfied(
                self.ctx, {"kind": "pr", "number": PR, "requested": False}, parked
            )

        self.assertTrue(allowed)
        self.assertTrue(satisfied)

    def test_claim_round_trips_parked_provider_update_watermark(self):
        record = ClaimRecord(
            resource=ResourceIdentity(REPO, ResourceKind.PR, PR),
            claim_id_utc_ms=1,
            generation="generation",
            run_id="run",
            environment_id="host",
            lifecycle=ClaimLifecycle.WAITING,
            wake_condition="status:LAND-STOPPED",
            wake_updated_at_utc_ms=1_797_242_400_000,
        )

        restored = ClaimRecord.from_dict(record.to_dict())

        self.assertEqual(restored.wake_updated_at_utc_ms, 1_797_242_400_000)
        historical = record.to_dict()
        historical.pop("wake_updated_at_utc_ms")
        self.assertIsNone(ClaimRecord.from_dict(historical).wake_updated_at_utc_ms)

    def finish_context(self, provider_time):
        resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
        latest = SimpleNamespace(
            record=SimpleNamespace(
                generation="generation",
                run_id="run",
                checkpoint_oid="checkpoint-oid",
            ),
            oid="latest-oid",
        )
        authority = Mock()
        authority.verify.return_value = True
        authority.read.return_value = latest
        owner = SimpleNamespace(
            kind="pr",
            number=PR,
            generation="generation",
            run_id="run",
            resource=resource,
            authority=authority,
            supervisor=None,
            snapshot=latest,
            publisher=None,
        )
        pc = SimpleNamespace(
            DRY=False,
            LAND_TRIES=3,
            set_state=Mock(),
            pr_info=Mock(
                side_effect=lambda _number, **_kwargs: {
                    "state": "OPEN",
                    "headRefName": "feature",
                    "headRefOid": OLD_HEAD,
                    "baseRefName": "main",
                    "updatedAt": provider_time[0],
                }
            ),
            branch_head=lambda info: info["headRefOid"],
            shared_active_worker=lambda: (None, None),
            state_path=lambda _number: self.state_path,
            log=Mock(),
            ledger=Mock(),
        )
        ctx = SimpleNamespace(
            pc=pc,
            pr=PR,
            head=OLD_HEAD,
            first_head=OLD_HEAD,
            prev={"head": OLD_HEAD, "land_tries": {}},
            shared=SimpleNamespace(
                owner=owner,
                config={},
                restored_state={},
                publisher_factory=lambda *_args: None,
                verified=True,
            ),
            node="land",
            why="merge refused",
            counts={},
            external_context={},
            external_entry="resume",
        )
        return ctx, pc, authority

    def test_build_error_finish_parks_shared_retry_deadline(self):
        ctx, pc, authority = self.finish_context([PARKED_AT])
        ctx.shared.owner.kind = "issue"
        ctx.shared.owner.resource = ResourceIdentity(REPO, ResourceKind.ISSUE, PR)
        ctx.shared.build_error_retry_at = 2000
        pc.issue_set = Mock()
        with patch.object(shared_steps, "_visibility"), patch.object(shared_steps, "_deactivate"):
            status = shared_steps.finish(ctx, "BUILD-ERROR", {"group": "waiting"})
        self.assertEqual(status, "BUILD-ERROR")
        self.assertEqual(authority.park.call_args.kwargs["wake_condition"], "build-error-until:2000")

    def test_land_stop_finish_counts_attempt_and_parks_after_final_projection_time(self):
        provider_time = [PARKED_AT]
        ctx, pc, authority = self.finish_context(provider_time)

        def publish_final_checkpoint(_ctx, _owner):
            # Model the checkpoint projection posting its own final comment.
            provider_time[0] = UPDATED_AT
            return SimpleNamespace(status="confirmed", checkpoint_oid="checkpoint-oid")

        with patch.object(shared_steps, "_visibility"), patch.object(
            shared_steps, "_final_parked_checkpoint", side_effect=publish_final_checkpoint
        ):
            status = shared_steps.finish(ctx, "LAND-STOPPED", {"group": "parked"})

        self.assertEqual(status, "LAND-STOPPED")
        self.assertEqual(
            pc.set_state.call_args.kwargs["land_tries"], {OLD_HEAD: 1}
        )
        self.assertEqual(pc.set_state.call_args.kwargs["head"], OLD_HEAD)
        self.assertEqual(pc.pr_info.call_args.kwargs, {"fresh": True})
        self.assertEqual(
            authority.park.call_args.kwargs["wake_updated_at_utc_ms"],
            int(shared_steps._provider_timestamp(UPDATED_AT) * 1000),
        )

    def test_land_stop_finish_stays_recoverable_without_provider_watermark(self):
        ctx, pc, authority = self.finish_context([None])

        with patch.object(shared_steps, "_visibility"), patch.object(
            shared_steps,
            "_final_parked_checkpoint",
            return_value=SimpleNamespace(
                status="confirmed", checkpoint_oid="checkpoint-oid"
            ),
        ):
            status = shared_steps.finish(ctx, "LAND-STOPPED", {"group": "parked"})

        self.assertEqual(status, "RECOVERY-RETRY")
        authority.park.assert_not_called()
        pc.log.assert_any_call(
            f"#{PR} cannot confirm the final LAND-STOPPED provider update watermark; leaving the claim recoverable"
        )


if __name__ == "__main__":
    unittest.main()
