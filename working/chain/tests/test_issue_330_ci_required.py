"""Only configured failures should route CI to a fixer."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_steps


class RequiredCiRouting(unittest.TestCase):
    def route(self, failures, rerun=False):
        calls = []

        def fold_or_red(_pr, **_kwargs):
            calls.append(("fold",))
            return "a" * 40

        pc = SimpleNamespace(
            CHECKS=("ci/tests",), DRY=False, DRIFT_TRIES=3, WORK=Path("/tmp"),
            FoldResource=type("FoldResource", (Exception,), {}), FoldRed=type("FoldRed", (Exception,), {}),
            ci_red=lambda *_: failures,
            fold_or_red=fold_or_red, pr_info=lambda *_args, **_kwargs: {},
            branch_head=lambda _info: "a" * 40, fetch=lambda _info: "b" * 40,
            contains_main=lambda *_: True, base_remote_ref=lambda: "origin/main",
            foreign_platform_ci_failures=lambda checks: calls.append(("platform", checks)) or [],
            main_flake_rerun=lambda _pr, _head, checks: calls.append(("rerun", checks)) or rerun,
            ci_findings=lambda _pr, _round, _head, checks, _foreign=None, main=None: calls.append(("findings", checks, main)),
            log=lambda *_: None, set_state=lambda *_args, **_kwargs: None,
            ledger=lambda **_kwargs: None,
        )
        ctx = SimpleNamespace(pc=pc, pr=330, counts={"rounds": 1})
        return chain_steps.ci_red(ctx, {}), calls, ctx

    def test_optional_and_empty_do_not_route(self):
        for failures in ([], [{"name": "optional", "conclusion": "FAILURE"}]):
            with self.subTest(failures=failures):
                outcome, calls, _ctx = self.route(failures)
                self.assertEqual(outcome, "not_red")
                self.assertEqual(calls, [])

    def test_required_only_reaches_rerun_and_fixer(self):
        required = {"context": "ci/tests", "state": "FAILURE"}
        optional = {"name": "optional", "conclusion": "FAILURE"}
        for failures in ([required], [optional, required], [required, optional]):
            with self.subTest(failures=failures):
                outcome, calls, ctx = self.route(failures)
                self.assertEqual(outcome, "red")
                self.assertEqual(calls, [("fold",), ("platform", [required]), ("rerun", [required]),
                                         ("findings", [required], "b" * 40)])
                self.assertEqual(ctx.red_bad, [required])

    def test_required_rerun_does_not_launch_fixer(self):
        outcome, calls, _ctx = self.route([{"name": "ci/tests"}, {"name": "optional"}], rerun=True)
        self.assertEqual(outcome, "not_red")
        self.assertEqual([call[0] for call in calls], ["fold", "platform", "rerun"])


if __name__ == "__main__":
    unittest.main()
