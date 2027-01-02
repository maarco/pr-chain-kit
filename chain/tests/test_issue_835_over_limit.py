"""#835: an extra place for an approved landing must not turn into a place for feedback work."""
import fixture_config  # noqa: F401,I001

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps

HEAD = "a" * 40


class ApprovedOverLimit(unittest.TestCase):
    def context(self, signal, *, over_limit):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        state_path = Path(folder.name) / "STATE.json"
        state_path.write_text(json.dumps({
            "status": "AWAIT-HUMAN", "gate_head": HEAD, "gate_at": "2026-01-01T10:00:00Z",
        }))
        prepare_seed = Mock(return_value=state_path)
        pc = SimpleNamespace(
            STOPFILE=SimpleNamespace(exists=lambda: False),
            state_path=lambda _number: state_path,
            pr_info=lambda _number: {"headRefOid": HEAD, "files": []},
            UI_RE=re.compile(r"\.tsx$"),
            classify_dependency_pr=lambda _info: SimpleNamespace(needs_human=False),
            branch_head=lambda info: info["headRefOid"],
            human_signal=Mock(return_value=(signal, "please change this")),
            prepare_shared_human_seed=prepare_seed,
        )
        ctx = SimpleNamespace(
            pc=pc,
            pr=81,
            info=None,
            a=SimpleNamespace(vision_ok=False),
            counts={},
            external_entry="auto",
            external_context={},
            shared=SimpleNamespace(
                verified=True,
                owner=SimpleNamespace(kind="pr"),
                over_limit=over_limit,
                restored_state={},
            ),
        )
        return ctx, prepare_seed

    def test_over_limit_landing_stops_if_approval_becomes_feedback(self):
        ctx, prepare_seed = self.context("feedback", over_limit=True)

        result = shared_steps.shared_resume_dispatch(ctx, None)

        self.assertEqual(result, "unknown")
        self.assertIn("approval", ctx.why)
        prepare_seed.assert_not_called()

    def test_feedback_still_reaches_the_fixer_when_the_run_has_a_place(self):
        ctx, prepare_seed = self.context("feedback", over_limit=False)

        result = shared_steps.shared_resume_dispatch(ctx, None)

        self.assertEqual(result, "resume_seed_check")
        prepare_seed.assert_called_once()

    def test_approved_over_limit_landing_still_proceeds(self):
        ctx, prepare_seed = self.context("approved", over_limit=True)

        result = shared_steps.shared_resume_dispatch(ctx, None)

        self.assertEqual(result, "resume_land_try")
        prepare_seed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
