"""#547: claims mode counts retries for machine-caused PR end states and wakes until retry_cap."""
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import shared_config
import shared_steps
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind

REPO = "sample/example"
PR = 42
OLD_HEAD = "a" * 40
NEW_HEAD = "b" * 40


def make_parked_snapshot(condition="status:NO-VERDICT", *, reason="no PASS/FAIL line"):
    resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
    record = SimpleNamespace(
        resource=resource,
        lifecycle=ClaimLifecycle.WAITING,
        generation="gen-1",
        environment_id="env-1",
        wake_condition=condition,
        park_reason=reason,
        wake_updated_at_utc_ms=None,
        checkpoint_oid="cp-1",
        pending_effect=None,
    )
    return SimpleNamespace(record=record, oid="snap-1")


class SharedRetryCapTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.state_path = self.root / "prs" / str(PR) / "STATE.json"
        self.info = {
            "number": PR,
            "state": "OPEN",
            "headRefOid": OLD_HEAD,
            "labels": [],
        }
        self.pc = SimpleNamespace(
            RETRYABLE=("NO-VERDICT", "UI-NO-VERDICT", "ERROR", "STACK-DOWN", "FETCH-FAILED", "CI-TIMEOUT", "CI-RED", "MAIN-MOVING"),
            RETRY_CAP=3,
            NEEDS_PERSON_LABEL="chain/needs-person",
            UI_STACK=None,
            branch_head=lambda info: info["headRefOid"],
            pr_info=Mock(side_effect=lambda _n, **_kw: dict(self.info)),
            state_path=lambda _n: self.state_path,
        )
        self.ctx = SimpleNamespace(
            pc=self.pc,
            pr=PR,
            head=OLD_HEAD,
            first_head=OLD_HEAD,
            prev={},
            st0={},
            shared=SimpleNamespace(restored_state={}),
            external_entry="auto",
            external_context={},
        )

    def _wake(self, condition="status:NO-VERDICT", saved_state=None, *, requested=False):
        snap = make_parked_snapshot(condition)
        state = {"status": "NO-VERDICT", "head": OLD_HEAD, **(saved_state or {})}
        remote = SimpleNamespace(claim_snapshot=snap, manifest={"workflow_state": {"saved_state": state}})
        selected = {"kind": "pr", "number": PR, "requested": requested}
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            return (
                shared_steps._wake_satisfied(self.ctx, selected, snap)[1],
                shared_steps._resting_claim_wake_satisfied(self.ctx, selected, snap),
            )

    def test_retryable_park_wakes_until_cap_then_stops(self):
        # Missing retries (legacy checkpoint) and counts below cap wake automatically.
        self.assertEqual(self._wake(), (True, True))
        self.assertEqual(self._wake(saved_state={"retries": {OLD_HEAD: 1}}), (True, True))
        self.assertEqual(self._wake(saved_state={"retries": {OLD_HEAD: 2}}), (True, True))
        # At cap, same head stays parked while moved head or explicit run wakes.
        self.assertEqual(self._wake(saved_state={"retries": {OLD_HEAD: 3}}), (False, False))
        self.assertEqual(self._wake(saved_state={"retries": {OLD_HEAD: 3}}, requested=True), (True, True))
        self.info["headRefOid"] = NEW_HEAD
        self.assertEqual(self._wake(saved_state={"retries": {OLD_HEAD: 3}}), (True, True))

    def test_retry_cap_wakes_when_person_removes_needs_person_label(self):
        capped = {"retries": {OLD_HEAD: 3}, "chain_label": "chain/needs-person"}
        self.info["labels"] = [{"name": "chain/needs-person"}]
        self.assertEqual(self._wake(saved_state=capped), (False, False))
        # Missing labels key fails closed.
        self.info.pop("labels")
        self.assertEqual(self._wake(saved_state=capped), (False, False))
        # Removing the label releases the cap at the same head.
        self.info["labels"] = []
        self.assertEqual(self._wake(saved_state=capped), (True, True))

    def test_stack_down_without_ui_stack_does_not_auto_retry(self):
        self.assertEqual(self._wake("status:STACK-DOWN", {"status": "STACK-DOWN"}), (False, False))
        self.pc.UI_STACK = Path("/tmp/ui_stack.py")
        self.assertEqual(self._wake("status:STACK-DOWN", {"status": "STACK-DOWN"}), (True, True))

    def test_retryable_state_fields_increment_and_respect_release_reset(self):
        self.ctx.shared.restored_state = {"saved_state": {"head": OLD_HEAD, "retries": {OLD_HEAD: 1}}}
        self.assertEqual(shared_steps._retryable_state_fields(self.ctx), {"head": OLD_HEAD, "retries": {OLD_HEAD: 2}})

        # Moving to a new head resets the per-head counter to 1.
        self.ctx.head = NEW_HEAD
        self.assertEqual(shared_steps._retryable_state_fields(self.ctx), {"head": NEW_HEAD, "retries": {NEW_HEAD: 1}})

        # Remote restored_state overrides stale local STATE.json on another host.
        self.ctx.head = OLD_HEAD
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({"head": OLD_HEAD, "retries": {OLD_HEAD: 1}}), encoding="utf-8")
        self.ctx.shared.restored_state = {"saved_state": {"head": OLD_HEAD, "retries": {OLD_HEAD: 2}}}
        self.assertEqual(shared_steps._retryable_state_fields(self.ctx), {"head": OLD_HEAD, "retries": {OLD_HEAD: 3}})

        # In-run lift_or_release reset in ctx.st0 overrides stale restored_state.
        self.ctx.st0 = {"head": OLD_HEAD, "retries": {}}
        self.assertEqual(shared_steps._retryable_state_fields(self.ctx), {"head": OLD_HEAD, "retries": {OLD_HEAD: 1}})

    def test_shared_end_counts_retries_and_labels_needs_person_at_cap(self):
        recorded = []
        stages = []

        def fake_set_state(_n, **kw):
            recorded.append(kw)
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            cur = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
            cur.update(kw)
            self.state_path.write_text(json.dumps(cur), encoding="utf-8")
            return cur

        def fake_visibility(_ctx, _owner, _event_id, *, stage=None, **_kw):
            stages.append(stage)
            return True

        resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
        latest = SimpleNamespace(
            record=SimpleNamespace(generation="gen-1", run_id="run-1", checkpoint_oid="cp-2")
        )
        authority = SimpleNamespace(
            verify=Mock(return_value=True),
            read=Mock(return_value=latest),
            park=Mock(),
        )
        owner = SimpleNamespace(
            kind="pr",
            number=PR,
            resource=resource,
            generation="gen-1",
            run_id="run-1",
            authority=authority,
            supervisor=None,
            snapshot=latest,
        )
        self.pc.DRY = False
        self.pc.set_state = fake_set_state
        self.pc.log = lambda *_a: None
        self.pc.ledger = lambda **_kw: None
        self.pc.FLOW = {"end_states": {"NO-VERDICT": {"group": "parked", "retryable": True, "means": "no verdict"}}}
        self.ctx.node = "review"
        self.ctx.why = "reviewer wrote no PASS/FAIL line"
        self.ctx.shared.owner = owner

        cp_result = SimpleNamespace(status="confirmed", checkpoint_oid="cp-2")
        with (
            patch.object(shared_steps, "_visibility", side_effect=fake_visibility),
            patch.object(shared_steps, "_worker_is_active", return_value=False),
            patch.object(shared_steps, "_final_parked_checkpoint", return_value=cp_result),
            patch.object(shared_steps, "_deactivate"),
        ):
            end_meta = self.pc.FLOW["end_states"]["NO-VERDICT"]
            for expected_count in (1, 2, 3):
                self.ctx.shared.owner = owner
                status = shared_steps.finish(self.ctx, "NO-VERDICT", end_meta)
                self.assertEqual(status, "NO-VERDICT")
                self.assertEqual(recorded[-1]["retries"], {OLD_HEAD: expected_count})
        self.assertEqual(stages, ["complete", "complete", "needs_person"])
        self.assertEqual(recorded[0]["chain_label"], "")
        self.assertEqual(recorded[1]["chain_label"], "")
        self.assertEqual(recorded[2]["chain_label"], "chain/needs-person")

    def test_accepted_checkpoint_versions_keep_runner_migration_compatible(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = shared_config.create_manifest(
                Path(tmp) / "cfg", root, {"repo": {"slug": REPO}, "accounts": {"checks": ["ci/tests"]}}
            )
            sections, _, prompts, guide = shared_config.load_manifest(manifest_path)
            with_host = deepcopy(sections)
            with_host["settings"]["runner"] = {"type": "host"}
            with patch.object(config, "SHARED_PROMPTS", prompts), patch.object(config.CFG, "field_guide", guide):
                # Adding runner.type=host preserves the existing no-runner checkpoint fingerprint.
                before = shared_steps.checkpoint_config_version(sections)
                after = shared_steps.checkpoint_config_version(with_host)
                self.assertEqual(before, after)
                # Legacy checkpoints saved when runner was hashed remain accepted.
                legacy_with_runner = shared_steps.checkpoint_config_version(with_host, with_runner=True)
                self.assertNotEqual(after, legacy_with_runner)
                self.assertIn(legacy_with_runner, shared_steps.accepted_checkpoint_config_versions(with_host))

    def test_shared_end_fails_closed_on_chain_label_when_visibility_skipped(self):
        recorded = []
        resource = ResourceIdentity(REPO, ResourceKind.PR, PR)
        latest = SimpleNamespace(record=SimpleNamespace(generation="gen-1", run_id="run-1", checkpoint_oid="cp-2"))
        authority = SimpleNamespace(verify=Mock(return_value=True), read=Mock(return_value=latest), park=Mock())
        owner = SimpleNamespace(
            kind="pr", number=PR, resource=resource, generation="gen-1", run_id="run-1",
            authority=authority, supervisor=None, snapshot=latest,
        )
        self.pc.DRY = False
        self.pc.set_state = lambda _n, **kw: recorded.append(kw) or kw
        self.pc.log = lambda *_a: None
        self.pc.ledger = lambda **_kw: None
        self.pc.FLOW = {"end_states": {"NO-VERDICT": {"group": "parked", "retryable": True, "means": "no verdict"}}}
        self.ctx.node = "review"
        self.ctx.why = "reviewer wrote no PASS/FAIL line"
        self.ctx.shared.owner = owner
        self.ctx.shared.restored_state = {"saved_state": {"head": OLD_HEAD, "retries": {OLD_HEAD: 2}}}
        cp_result = SimpleNamespace(status="confirmed", checkpoint_oid="cp-2")
        with (
            patch.object(shared_steps, "_visibility", return_value=False),
            patch.object(shared_steps, "_worker_is_active", return_value=False),
            patch.object(shared_steps, "_final_parked_checkpoint", return_value=cp_result),
            patch.object(shared_steps, "_deactivate"),
        ):
            shared_steps.finish(self.ctx, "NO-VERDICT", self.pc.FLOW["end_states"]["NO-VERDICT"])
        self.assertEqual(recorded[-1]["retries"], {OLD_HEAD: 3})
        self.assertEqual(recorded[-1]["chain_label"], "")

    def test_resume_dispatch_clears_counts_and_prefers_remote_state_on_retryable_wake(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({"status": "NO-VERDICT", "head": OLD_HEAD, "retries": {OLD_HEAD: 1}}))
        synced = []
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.set_state = lambda _n, **kw: synced.append(kw) or kw
        self.ctx.counts = {"review": 2}
        self.ctx.info = dict(self.info)
        self.ctx.shared.verified = True
        self.ctx.shared.owner = SimpleNamespace(kind="pr", number=PR)
        self.ctx.shared.restored_state = {
            "head": OLD_HEAD,
            "counts": {"review": 2},
            "saved_state": {"status": "NO-VERDICT", "head": OLD_HEAD, "retries": {OLD_HEAD: 2}},
        }
        route = shared_steps.shared_resume_dispatch(self.ctx, {})
        self.assertEqual(route, "new_pr")
        self.assertEqual(self.ctx.counts, {})
        self.assertEqual(synced[-1]["retries"], {OLD_HEAD: 2})


if __name__ == "__main__":
    unittest.main()
