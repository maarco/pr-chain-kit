"""#577: a shared worker that cannot start a fixer must not count as an agent rest."""
import fixture_config  # noqa: E402
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps  # noqa: E402


PR = 577
HEAD = "a" * 40


class MachineFixRetryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue577-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = str(self.root / "work")
        os.environ["PR_CHAIN_WT_ROOT"] = str(self.root / "wt")
        loader = importlib.machinery.SourceFileLoader("pc577", str(ROOT / "bin/pr-chain"))
        spec = importlib.util.spec_from_loader("pc577", loader)
        self.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(self.pc)
        self.pc.WORK.mkdir(parents=True, exist_ok=True)
        self.pc.WT_ROOT.mkdir(parents=True, exist_ok=True)
        self.pc.DRY = False
        self.pc.pr_info = lambda _pr: {
            "number": PR,
            "state": "OPEN",
            "isCrossRepository": False,
            "headRefName": "fix/issue-577",
            "headRefOid": HEAD,
        }
        self.pc.branch_head = lambda _info: HEAD
        self.pc.fetch = lambda _info: "main-head"
        self.pc.contains_main = lambda _head, _main: True
        self.pc.wt_for = lambda _directory: self.root / "wt" / "fixer"
        self.pc.make_wt = lambda worktree, _head: worktree.mkdir(parents=True, exist_ok=True)
        self.pc.drop_wt = lambda _worktree: None
        self.pc.public_pr_body = lambda _info: "PR body"
        self.pc.issues_text = lambda _info: "No linked issues."
        self.pc.render = lambda _prompt, **_values: "Fixer brief"
        self.pc.src_path = lambda _worktree: "src"
        self.pc.pr_body_guidance = lambda _info, _directory: ""
        self.pc.ledger = lambda **_fields: None
        self.pc.run_agent = lambda *_args, **_kwargs: {
            "rc": 125,
            "secs": 0,
            "sandbox_error": "shared worker refused the Git base tree",
        }

        def fake_sh(*args, **_kwargs):
            stdout = HEAD if "rev-parse" in args else ""
            return subprocess.CompletedProcess(args, 0, stdout, "")

        self.pc.sh = fake_sh

    def test_worker_start_failure_is_distinguished_from_no_report(self):
        verdict = self.root / "verdict.md"
        verdict.write_text("FAIL: fixture finding\n", encoding="utf-8")

        new_head, note = self.pc.fix(PR, 1, "fixture-model", verdict, HEAD, None)

        self.assertIsNone(new_head)
        self.assertTrue(note.startswith("fixer did not run:"), note)

    def test_fix_step_routes_worker_start_failure_to_machine_retry(self):
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                fix=lambda *_args, **_kwargs: (None, "fixer did not run: isolated worker unavailable"),
                log=lambda *_args: None,
            ),
            pr=PR,
            counts=defaultdict(int, rounds=1),
            a=SimpleNamespace(fix_model="fixture-model"),
            fixed_in=None,
            vp=Path("verdict.md"),
            head=HEAD,
            why="",
            src="",
            extra="",
            red_bad=None,
        )

        self.assertEqual(chain_steps.agent_fix(ctx, {"role": "fix"}), "machine_failure")

    def test_ui_fix_step_routes_worker_start_failure_to_machine_retry(self):
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                fix=lambda *_args, **_kwargs: (None, "fixer did not run: isolated worker unavailable"),
                log=lambda *_args: None,
                ledger=lambda **_fields: None,
            ),
            pr=PR,
            counts=defaultdict(int, rounds=1, ui_fails=1),
            a=SimpleNamespace(fix_model="fixture-model"),
            uvp=Path("ui-verdict.md"),
            uhead=HEAD,
            head=HEAD,
            why="",
        )

        self.assertEqual(chain_steps.agent_ui_fix(ctx, {}), "machine_failure")

    def test_redesign_worker_start_failure_does_not_consume_redesign_attempt(self):
        updates = []
        prs = self.pc.WORK / "prs" / str(PR)
        prs.mkdir(parents=True, exist_ok=True)

        def set_state(_pr, **fields):
            updates.append(fields)

        self.pc.set_state = set_state
        self.pc.finding_history = lambda *_args: []
        self.pc.log = lambda *_args: None
        self.pc.resolve_cmd = lambda model: model
        self.pc.fix = lambda *_args, **_kwargs: (None, "fixer did not run: isolated worker unavailable")
        ctx = SimpleNamespace(
            pc=self.pc,
            pr=PR,
            st0={"redesigns": 0},
            first_head=HEAD,
            head=HEAD,
            rested=self.pc.REST_STOP,
            a=SimpleNamespace(redesign_model="fixture-model"),
            why="",
        )

        self.assertEqual(chain_steps.agent_redesign(ctx, {}), "machine_failure")
        self.assertFalse(any("redesigns" in fields for fields in updates), updates)

    def test_landing_worker_start_failure_does_not_consume_landing_attempt(self):
        state_path = self.root / "state.json"
        state_path.write_text(json.dumps({"land_fixes": {}}), encoding="utf-8")
        updates = []

        def set_state(_pr, **fields):
            updates.append(fields)

        pc = SimpleNamespace(
            LAND_FIX_CAP=2,
            DRY=False,
            state_path=lambda _pr: state_path,
            set_state=set_state,
            fix=lambda *_args, **_kwargs: (None, "fixer did not run: isolated worker unavailable"),
            log=lambda *_args: None,
            ledger=lambda **_fields: None,
        )
        ctx = SimpleNamespace(
            pc=pc,
            pr=PR,
            cur=HEAD,
            counts=defaultdict(int, land_laps=1),
            a=SimpleNamespace(fix_model="fixture-model"),
            gp=Path("gate.md"),
            how="landing audit",
            why="",
        )

        self.assertEqual(chain_steps.agent_land_fix(ctx, {}), "machine_failure")
        self.assertFalse(any("land_fixes" in fields for fields in updates), updates)

    def test_agent_no_report_still_takes_the_counted_rest_path(self):
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                fix=lambda *_args, **_kwargs: (None, "fixer said NO-REPORT"),
                log=lambda *_args: None,
            ),
            pr=PR,
            counts=defaultdict(int, rounds=1),
            a=SimpleNamespace(fix_model="fixture-model"),
            fixed_in=None,
            vp=Path("verdict.md"),
            head=HEAD,
            why="",
            src="",
            extra="",
            red_bad=None,
        )

        self.assertEqual(chain_steps.agent_fix(ctx, {"role": "fix"}), "nothing")

    def test_fix_step_machine_failure_edge_is_retryable(self):
        flow = json.loads((ROOT / "chain/flow.json").read_text(encoding="utf-8"))

        for node in ("fix", "ui_fix", "redesign", "land_fix"):
            self.assertEqual(flow["nodes"][node]["next"]["machine_failure"], "RECOVERY-RETRY", node)
        self.assertEqual(flow["nodes"]["fix"]["next"]["nothing"], "RESTING")
        self.assertTrue(flow["end_states"]["RECOVERY-RETRY"]["retryable"])


if __name__ == "__main__":
    unittest.main()
