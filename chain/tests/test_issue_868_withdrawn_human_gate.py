"""#868: an approval withdrawn after wake leaves the human gate parked."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fixture_config  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_engine
import shared_steps
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind

ROOT = Path(__file__).resolve().parents[2]
PR = 868
HEAD = "a" * 40
GATE_AT = "2026-12-30T10:00:00Z"
GATE_COMMENT = "Screenshots are ready for approval."


class WithdrawnHumanGateResumeTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state_path = Path(scratch.name) / "prs" / str(PR) / "STATE.json"
        self.state_path.parent.mkdir(parents=True)
        self.saved_state = {
            "status": "AWAIT-HUMAN",
            "head": HEAD,
            "gate_head": HEAD,
            "gate_at": GATE_AT,
            "gate_comment": GATE_COMMENT,
            "why": "waiting for a person",
        }
        self.state_path.write_text(json.dumps(self.saved_state), encoding="utf-8")
        resource = ResourceIdentity("sample/example", ResourceKind.PR, PR)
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

        def set_state(_number, **fields):
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
            saved.update(fields)
            self.state_path.write_text(json.dumps(saved), encoding="utf-8")

        self.signal = Mock(side_effect=[("approved", GATE_AT), (None, None)])
        self.pc = SimpleNamespace(
            STOPFILE=SimpleNamespace(exists=lambda: False),
            DRY=False,
            LAND_TRIES=3,
            LIM={"max_steps": 4},
            RETRYABLE=(),
            state_path=lambda _number: self.state_path,
            pr_info=Mock(return_value={"state": "OPEN", "headRefOid": HEAD}),
            branch_head=lambda info: info["headRefOid"],
            human_signal=self.signal,
            set_state=set_state,
            log=Mock(),
            ledger=Mock(),
        )
        self.ctx = SimpleNamespace(
            pc=self.pc,
            pr=PR,
            info={"state": "OPEN", "headRefOid": HEAD},
            head=HEAD,
            first_head=HEAD,
            prev={},
            counts={},
            why="",
            a=SimpleNamespace(),
            limits={},
            node=None,
            external_entry="resume",
            external_context={},
            shared=SimpleNamespace(
                owner=owner,
                verified=True,
                config={
                    "github": {
                        "stage_labels": {"human_gate": "pr-chain/human-gate"}
                    }
                },
                restored_state={"saved_state": self.saved_state},
                resume_status=None,
                over_limit=False,
            ),
        )
        self.authority = authority
        self.owner = owner

    def test_approval_withdrawn_after_wake_finishes_at_the_same_human_gate(self):
        selected = {
            "kind": "pr",
            "number": PR,
            "requested": False,
            "pr": {"number": PR, "state": "OPEN", "headRefOid": HEAD},
        }
        snapshot = SimpleNamespace(
            oid="parked-claim",
            record=SimpleNamespace(
                resource=self.owner.resource,
                lifecycle=ClaimLifecycle.WAITING,
                wake_condition="status:AWAIT-HUMAN",
                pending_effect=None,
            ),
        )
        with (
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=None),
            patch.object(shared_steps, "_machine_park_wakes", return_value=None),
            patch.object(shared_steps, "claim_status_mismatch", return_value=None),
        ):
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, snapshot), (True, True))

        flow_path = ROOT / "docs/specs/github-coordination/proposed/workflow.json"
        flow = json.loads(flow_path.read_text(encoding="utf-8"))
        activity = SimpleNamespace(update=Mock(), clear=Mock())
        with (
            patch.object(chain_engine.shared_steps, "before_node", return_value=True),
            patch.object(chain_engine.shared_activity, "looking"),
            patch.object(shared_steps, "_visibility") as visibility,
            patch.object(
                shared_steps,
                "_final_parked_checkpoint",
                return_value=SimpleNamespace(status="confirmed", checkpoint_oid="checkpoint-oid"),
            ),
            patch.object(shared_steps, "_deactivate"),
            patch.object(shared_steps, "_note_place"),
        ):
            result = chain_engine._run_nodes(
                self.ctx,
                self.ctx.a,
                "shared_resume_dispatch",
                flow["nodes"],
                flow["end_states"],
                activity,
            )

        self.assertEqual(result, "AWAIT-HUMAN")
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "AWAIT-HUMAN")
        self.assertEqual(saved["gate_head"], HEAD)
        self.assertEqual(saved["gate_at"], GATE_AT)
        self.assertEqual(saved["gate_comment"], GATE_COMMENT)
        self.authority.park.assert_called_once()
        self.assertEqual(
            self.authority.park.call_args.kwargs["wake_condition"],
            "status:AWAIT-HUMAN",
        )
        self.authority.release.assert_not_called()
        self.assertTrue(
            any(call.kwargs.get("stage") == "human_gate" for call in visibility.call_args_list)
        )
        self.assertEqual(self.signal.call_count, 2)

    def test_approval_added_again_after_gate_parked_lands_on_next_pass(self):
        selected = {
            "kind": "pr",
            "number": PR,
            "requested": False,
            "pr": {"number": PR, "state": "OPEN", "headRefOid": HEAD},
        }
        snapshot = SimpleNamespace(
            oid="parked-claim",
            record=SimpleNamespace(
                resource=self.owner.resource,
                lifecycle=ClaimLifecycle.WAITING,
                wake_condition="status:AWAIT-HUMAN",
                pending_effect=None,
            ),
        )
        with (
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=None),
            patch.object(shared_steps, "_machine_park_wakes", return_value=None),
            patch.object(shared_steps, "claim_status_mismatch", return_value=None),
        ):
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, snapshot), (True, True))

        flow_path = ROOT / "docs/specs/github-coordination/proposed/workflow.json"
        flow = json.loads(flow_path.read_text(encoding="utf-8"))
        activity = SimpleNamespace(update=Mock(), clear=Mock())
        with (
            patch.object(chain_engine.shared_steps, "before_node", return_value=True),
            patch.object(chain_engine.shared_activity, "looking"),
            patch.object(shared_steps, "_visibility"),
            patch.object(
                shared_steps,
                "_final_parked_checkpoint",
                return_value=SimpleNamespace(status="confirmed", checkpoint_oid="checkpoint-oid"),
            ),
            patch.object(shared_steps, "_deactivate"),
            patch.object(shared_steps, "_note_place"),
        ):
            first_pass = chain_engine._run_nodes(
                self.ctx,
                self.ctx.a,
                "shared_resume_dispatch",
                flow["nodes"],
                flow["end_states"],
                activity,
            )

        self.assertEqual(first_pass, "AWAIT-HUMAN")
        self.authority.park.assert_called_once()
        self.signal = Mock(side_effect=[("approved", GATE_AT), ("approved", GATE_AT)])
        self.pc.human_signal = self.signal
        with (
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=None),
            patch.object(shared_steps, "_machine_park_wakes", return_value=None),
            patch.object(shared_steps, "claim_status_mismatch", return_value=None),
        ):
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, snapshot), (True, True))
        self.assertEqual(shared_steps.shared_resume_dispatch(self.ctx, {}), "resume_land_try")
        self.assertEqual(self.ctx.approved["gate_head"], HEAD)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
