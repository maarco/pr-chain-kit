"""#1031: a reopened PR with a deleted checkpoint starts a fresh claim."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps


class ReopenedPullRequestWake(unittest.TestCase):
    def test_released_open_pr_is_eligible_when_its_checkpoint_branch_is_gone(self):
        resource = SimpleNamespace(
            kind=SimpleNamespace(value="pr"),
            number=1031,
        )
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                checkpoint_ref="refs/heads/pr-chain-staging/pr-1031/old/run",
                checkpoint_oid="a" * 40,
                checkpoint_operation_id="checkpoint-operation",
            ),
            oid="claim",
        )
        ctx = SimpleNamespace(
            shared=SimpleNamespace(workflow={}),
            pc=SimpleNamespace(
                pr_info=lambda _number, fresh=False: {"state": "OPEN"}
            ),
        )

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=None):
            self.assertTrue(shared_steps._can_restore_claim(ctx, snapshot))

    def test_open_pr_with_deleted_checkpoint_wakes_as_a_fresh_run(self):
        resource = SimpleNamespace(
            kind=SimpleNamespace(value="pr"),
            number=1031,
        )
        record = SimpleNamespace(
            resource=resource,
            checkpoint_ref="refs/heads/pr-chain-staging/pr-1031/old/run",
            checkpoint_oid="a" * 40,
            checkpoint_operation_id="checkpoint-operation",
            generation="generation",
            lifecycle="waiting",
            wake_condition="status:AWAIT-HUMAN",
            pending_effect=None,
        )
        snapshot = SimpleNamespace(record=record, oid="claim")
        authority = SimpleNamespace(
            store=SimpleNamespace(read_checkpoint_ref_oid=lambda _ref: None)
        )
        ctx = SimpleNamespace(
            shared=SimpleNamespace(authority=authority, workflow={}),
            pc=SimpleNamespace(DRY=False),
            external_context={},
        )
        selected = {
            "kind": "pr",
            "number": 1031,
            "pr": {"number": 1031, "state": "OPEN"},
        }

        with (
            patch.object(shared_steps, "_read_remote_checkpoint", return_value=None),
            patch.object(
                shared_steps, "_local_save", return_value={"status": "CLOSED"}
            ),
            patch.object(
                shared_steps, "claim_status_mismatch", return_value="old close"
            ),
        ):
            allowed, satisfied = shared_steps._wake_satisfied(ctx, selected, snapshot)

        self.assertTrue(allowed)
        self.assertTrue(satisfied)


if __name__ == "__main__":
    unittest.main()
