"""#726: a capacity-full refusal names the pull request it refused."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps


class CapacityFullLogTest(unittest.TestCase):
    def test_capacity_full_log_names_the_refused_pull_request(self):
        resource = object()
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                generation="capacity-generation",
                run_id="capacity-run",
            )
        )
        authority = SimpleNamespace(
            verify=Mock(return_value=True),
            release=Mock(),
        )
        pc = SimpleNamespace(DRY=False, LIM={}, log=Mock())
        ctx = SimpleNamespace(
            pc=pc,
            limits={},
            shared=SimpleNamespace(
                authority=authority,
                handoff=False,
                owner=None,
                pr_number=41,
                pr_snapshot=snapshot,
                verification_delay=None,
            ),
        )

        with patch("shared_capacity.reserve", return_value=False):
            self.assertEqual(shared_steps.shared_pr_verify(ctx, {}), "capacity_full")
        authority.release.assert_called_once_with(
            resource,
            "capacity-generation",
            "capacity-run",
            stage="capacity-full",
        )
        shared_steps.finish(ctx, "IDLE", {"group": "waiting", "means": "capacity"})

        self.assertIn("PR #41", pc.log.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
