"""#804: each fresh PR run gets fresh per-run workflow counts."""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_engine
import chain_steps
import shared_steps

PR = 804
OLD_HEAD = "a" * 40
NEW_HEAD = "b" * 40
SAVED_COUNTS = {"rounds": 4, "audits": 2}


class ResumeRoundCountsTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.info = {"state": "OPEN", "headRefOid": OLD_HEAD}
        self.pc = SimpleNamespace(
            STOPFILE=SimpleNamespace(exists=lambda: False),
            RETRYABLE=("NO-VERDICT", "ERROR", "CI-RED"),
            DRY=False,
            state_path=lambda _pr: root / "STATE.json",
            set_state=Mock(),
            branch_head=lambda info: info["headRefOid"],
            pr_info=lambda _pr: dict(self.info),
            log=Mock(),
            carried_pass=Mock(return_value=OLD_HEAD),
            LIM={"max_steps": 10},
        )

    def context(self, saved_state, *, current_head=OLD_HEAD, external_context=None):
        self.info["headRefOid"] = current_head
        return SimpleNamespace(
            pc=self.pc,
            pr=PR,
            info=dict(self.info),
            counts=defaultdict(int),
            prev={},
            why="",
            shared=SimpleNamespace(
                verified=True,
                owner=SimpleNamespace(kind="pr"),
                restored_state={"saved_state": saved_state, "counts": dict(SAVED_COUNTS)},
                resume_status=None,
            ),
            external_entry="resume",
            external_context=external_context or {},
        )

    def test_new_runs_clear_counts_for_restart_statuses_and_moved_heads(self):
        cases = (
            ("RESTING", OLD_HEAD, {"head": OLD_HEAD}, None),
            ("RECOVERY-RETRY", OLD_HEAD, {"head": OLD_HEAD}, None),
            ("RECOVERY-RETRY", NEW_HEAD, {"head": OLD_HEAD}, None),
            ("WAITING-CI", NEW_HEAD, {"head": OLD_HEAD, "gate_head": OLD_HEAD}, None),
            ("LAND-STOPPED", NEW_HEAD, {"head": OLD_HEAD, "gate_head": OLD_HEAD}, None),
            ("BATCH-READY", NEW_HEAD, {"head": OLD_HEAD, "gate_head": OLD_HEAD}, None),
            (
                "BATCH-READY",
                OLD_HEAD,
                {"head": OLD_HEAD, "gate_head": OLD_HEAD},
                {"batch_ready_unapproved": True},
            ),
        )
        for status, current_head, fields, external_context in cases:
            with self.subTest(status=status, current_head=current_head, external_context=external_context):
                ctx = self.context({"status": status, **fields}, current_head=current_head,
                                   external_context=external_context)
                self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
                self.assertEqual(ctx.counts, {})

    def test_same_head_ci_wait_keeps_counts_when_it_starts_the_next_review_run(self):
        ctx = self.context(
            {
                "status": "WAITING-CI",
                "head": OLD_HEAD,
                "gate_head": OLD_HEAD,
                "ci_wait": "review",
                "ci_settled": True,
            }
        )

        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
        self.assertEqual(ctx.counts, SAVED_COUNTS)

    def test_released_needs_person_with_new_head_starts_fresh_counts(self):
        ctx = self.context({"status": "NEEDS-PERSON", "head": OLD_HEAD}, current_head=NEW_HEAD)
        ctx.shared.restored_state["counts"] = {"rounds": 4}

        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
        self.assertEqual(ctx.counts["rounds"], 0)

    def test_running_checkpoint_keeps_counts_after_a_process_crash(self):
        ctx = self.context({"status": "running", "head": OLD_HEAD})

        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
        self.assertEqual(ctx.counts, SAVED_COUNTS)

    def test_round_four_landing_retry_reaches_carry_gate_after_main_moves(self):
        ctx = self.context(
            {"status": "RECOVERY-RETRY", "head": OLD_HEAD, "gate_head": OLD_HEAD},
            current_head=NEW_HEAD,
        )
        chain_steps.init(ctx)
        ctx.shared = SimpleNamespace(
            verified=True,
            owner=SimpleNamespace(kind="pr"),
            restored_state={
                "saved_state": {"status": "RECOVERY-RETRY", "head": OLD_HEAD, "gate_head": OLD_HEAD},
                "counts": dict(SAVED_COUNTS),
            },
            resume_status=None,
        )

        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
        ctx.shared.owner = None
        flow = {
            "nodes": {
                "round": {
                    "do": "pass",
                    "count": "rounds",
                    "limit": "max_rounds",
                    "on_limit": "RESTING",
                    "next": {"ok": "carry_gate"},
                },
                "carry_gate": {
                    "do": "carry_gate",
                    "next": {"moved": "continue", "same_head": "continue", "none": "continue"},
                },
                "continue": {"do": "pass", "next": {"ok": "CONTINUED"}},
            },
            "end_states": {
                "RESTING": {"group": "parked", "means": "round cap"},
                "CONTINUED": {"group": "finished", "means": "carried gate PASS"},
            },
        }
        ctx.a = SimpleNamespace(max_rounds=4)
        ctx.limits = {"max_rounds": 4, "max_steps": 10}

        result = chain_engine._run_nodes(ctx, ctx.a, "round", flow["nodes"], flow["end_states"], Mock())

        self.assertEqual(result, "CONTINUED")
        self.assertEqual(ctx.carry_old, OLD_HEAD)
        self.pc.carried_pass.assert_called_once_with(PR, NEW_HEAD)


if __name__ == "__main__":
    unittest.main()
