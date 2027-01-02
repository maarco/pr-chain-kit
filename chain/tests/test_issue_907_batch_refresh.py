"""#907: the batch planned after a merge must include claims that arrived during that merge."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
pc_loader = importlib.machinery.SourceFileLoader("prchain_907_batch_refresh", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(pc_loader.name, pc_loader))
pc_loader.exec_module(pc)


class BatchRefresh(unittest.TestCase):
    def lap(self, second_scan_error=None):
        """One batch step whose open batch is merged while #2 becomes ready. Returns the claim scans, the plans, the numbers
        whose claims were held at each plan, the step's rows and its log."""
        states = {1: {"status": "BATCH-READY", "gate_head": "a" * 40}}
        scans, held, planned, held_at_plan, lines = [], set(), [], [], []

        def scan_ready_claims(_authority, batch, leave_queued=False):
            scans.append((batch.get("pr"), leave_queued))
            if second_scan_error and len(scans) == 2:
                raise second_scan_error
            pc.SHARED_BATCH_VERIFIED = set(states)
            return [(number, states[number]) for number in sorted(states)]

        def finish_merge(_batch, _live, _ready, rows, *_args, **_kwargs):
            states[2] = {"status": "BATCH-READY", "gate_head": "b" * 40}
            rows.append((9, "MERGED"))
            closed = {"pr": None, "queue": [], "held": []}
            pc.batch_save(closed)
            return closed, False

        def plan(_batch, _live, ready, *_args):
            planned.append(sorted(ready))
            held_at_plan.append(sorted(held))

        with tempfile.TemporaryDirectory() as tmp:
            pc_batch = Path(tmp) / "batch.json"
            pc_batch.write_text(json.dumps({"pr": 900, "heads": {}, "queue": [], "held": []}))
            with (
                patch.object(pc.CFG, "land_mode", "batch"),
                patch.object(pc, "BATCH", pc_batch),
                patch.object(pc, "DRY", False),
                patch.object(pc, "log", side_effect=lines.append),
                patch.object(pc, "_shared_batch_authority", return_value=object()),
                patch.object(pc, "_shared_batch_discover_open", return_value=None),
                patch.object(pc, "_shared_batch_open_members", side_effect=scan_ready_claims),
                patch.object(pc, "_shared_batch_activate", side_effect=lambda _a, members: held.update(m[0] for m in members)),
                patch.object(pc, "_shared_batch_finish_claims", side_effect=held.clear),
                patch.object(pc, "batch_ready", side_effect=lambda: dict(states)),
                patch.object(pc, "batch_open_step", side_effect=finish_merge),
                patch.object(pc, "pr_info", side_effect=lambda number: {
                    "state": "OPEN", "headRefName": f"pr-{number}", "headRefOid": states[number]["gate_head"],
                    "baseRefName": pc.CFG.branch, "isDraft": False, "labels": [], "reviewDecision": "APPROVED",
                }),
                patch.object(pc, "branch_head", side_effect=lambda info: info["headRefOid"]),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "batch_plan", side_effect=plan),
                patch.object(pc, "with_lock", side_effect=lambda fn, **_kwargs: fn()),
            ):
                rows = pc.batch_step(types.SimpleNamespace(), run_chains=False)
        return types.SimpleNamespace(scans=scans, planned=planned, held_at_plan=held_at_plan, rows=rows, lines=lines)

    def test_ready_pr_arriving_during_merge_is_in_the_next_batch(self):
        lap = self.lap()
        self.assertEqual(lap.planned, [[1, 2]], "the step that merged a batch plans the next one with everything that is ready")
        self.assertEqual(lap.scans, [(900, True), (None, True)], "the claims are read again once, after the batch has ended")
        self.assertEqual(lap.rows, [(9, "MERGED")])

    def test_only_claims_read_and_held_after_the_merge_are_planned(self):
        self.assertEqual(self.lap().held_at_plan, [[1, 2]])

    def test_a_failed_second_scan_keeps_the_merge_and_plans_nothing(self):
        lap = self.lap(second_scan_error=RuntimeError("GitHub did not answer"))
        self.assertEqual((lap.planned, lap.rows), ([], [(9, "MERGED")]))
        self.assertTrue([line for line in lap.lines if "GitHub did not answer" in line], lap.lines)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
