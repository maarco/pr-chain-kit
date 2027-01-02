"""Landing audits wait for exact-head required checks before running (#1302)."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps  # noqa: E402

SCRATCH = tempfile.TemporaryDirectory(prefix="pr-chain-1302-land-ci-")
unittest.addModuleCleanup(SCRATCH.cleanup)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(pathlib.Path(SCRATCH.name) / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_landing_ci", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_landing_ci", loader))
sys.modules["prchain_landing_ci"] = pc
loader.exec_module(pc)

HEAD = "a" * 40


def run(name, status="COMPLETED", conclusion="SUCCESS"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion, "databaseId": 1}


class LandingAuditWaitTest(unittest.TestCase):
    def setUp(self):
        self.old_checks = pc.kit.CHECKS
        pc.kit.CHECKS = ("ci/tests", "ci/lint")
        self.addCleanup(setattr, pc.kit, "CHECKS", self.old_checks)

    def test_missing_required_check_is_pending_while_another_check_runs(self):
        info = {"headRefOid": HEAD, "statusCheckRollup": [run("ci/lint"), run("ci/tests (amber)", "IN_PROGRESS", "")]}
        with patch.object(pc, "pr_checks", return_value=info):
            self.assertTrue(pc.ci_pending(1, HEAD))

    def test_missing_required_check_is_not_pending_after_all_checks_end(self):
        info = {"headRefOid": HEAD, "statusCheckRollup": [run("ci/lint"), run("extra")]}
        with patch.object(pc, "pr_checks", return_value=info):
            self.assertFalse(pc.ci_pending(1, HEAD))

    def context(self, state, names):
        audits, writes = [], []
        pc_stub = SimpleNamespace(
            DRY=False,
            ci_landing_status=lambda _pr, _head: (state, names),
            fold=lambda *_args: True,
            pr_info=lambda _pr: {"headRefOid": HEAD},
            branch_head=lambda _info: HEAD,
            audit_current=lambda *_args: (audits.append("audit") or "PASS", pathlib.Path("verdict.md"), HEAD),
            set_state=lambda _pr, **fields: writes.append(fields),
            ledger=lambda **_fields: None,
        )
        ctx = SimpleNamespace(pc=pc_stub, pr=1, a=SimpleNamespace(no_gate=False, gate_model="gate", fix_model="fix"),
                              from_gate=True, approved=None, head=HEAD, first_head=HEAD, cur=HEAD,
                              counts=defaultdict(int, land_laps=1), why="")
        return ctx, audits, writes

    def test_pending_check_holds_the_audit_and_saves_wait_state(self):
        ctx, audits, writes = self.context("pending", ["ci/tests"])
        self.assertEqual(chain_steps.agent_land_audit(ctx, {}), "pending")
        self.assertEqual(audits, [])
        self.assertEqual(writes[-1]["ci_wait"], "land-audit")
        self.assertEqual(writes[-1]["head"], HEAD)

    def test_red_check_routes_away_from_the_audit(self):
        ctx, audits, _writes = self.context("red", ["ci/tests"])
        self.assertEqual(chain_steps.agent_land_audit(ctx, {}), "red")
        self.assertEqual(audits, [])

    def test_missing_check_names_the_reason_and_does_not_start_the_audit(self):
        ctx, audits, _writes = self.context("missing", ["ci/tests"])
        self.assertEqual(chain_steps.agent_land_audit(ctx, {}), "missing")
        self.assertIn("ci/tests", ctx.why)
        self.assertEqual(audits, [])

    def test_moved_head_waits_before_covering_it(self):
        ctx, _audits, writes = self.context("pending", ["ci/tests"])
        covers = []
        ctx.head, ctx.cur = "b" * 40, HEAD
        ctx.pc.cover_moved_head = lambda *_args: (covers.append("audit") or "PASS", None, HEAD, "audit")
        self.assertEqual(chain_steps.agent_land_cover(ctx, {}), "pending")
        self.assertEqual(covers, [])
        self.assertEqual(writes[-1]["head"], HEAD)

    def test_landing_flow_handles_pending_red_and_missing_ci(self):
        flow = json.loads((ROOT / "chain/flow.json").read_text(encoding="utf-8"))
        for node_name in ("land_audit", "land_cover"):
            next_nodes = flow["nodes"][node_name]["next"]
            self.assertEqual(next_nodes.get("pending"), "WAITING-CI")
            self.assertEqual(next_nodes.get("red"), "CI-RED")
            self.assertEqual(next_nodes.get("missing"), "CI-MISSING")


if __name__ == "__main__":
    unittest.main()
