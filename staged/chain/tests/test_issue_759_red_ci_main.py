"""A red check is rechecked after the chain folds a newer main into the PR."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_steps  # noqa: I001


HEAD = "a" * 40
FOLDED_HEAD = "b" * 40
MAIN = "c" * 40
REQUIRED = {"name": "ci/tests", "conclusion": "FAILURE"}


class RedCiMain(unittest.TestCase):
    def setup_case(self, *, folded=False, conflict=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        calls = []
        state = {"head": HEAD, "contains_main": not folded}

        def fold_or_red(_pr, **kwargs):
            calls.append(("fold", kwargs))
            if conflict:
                return None
            if folded:
                state["head"] = FOLDED_HEAD
                state["contains_main"] = True
                return FOLDED_HEAD
            return HEAD

        pc = SimpleNamespace(
            CHECKS=("ci/tests",), DRY=False, DRIFT_TRIES=3, CFG=SimpleNamespace(branch="main"),
            WORK=Path(temp.name), FoldResource=type("FoldResource", (Exception,), {}),
            FoldRed=type("FoldRed", (Exception,), {}),
            ci_red=lambda _pr, head: calls.append(("ci", head)) or ([REQUIRED] if head == HEAD else []),
            fold_or_red=fold_or_red,
            pr_info=lambda *_args, **_kwargs: {},
            branch_head=lambda _info: state["head"],
            fetch=lambda _info: MAIN,
            contains_main=lambda _head, _main: state["contains_main"],
            base_remote_ref=lambda: "origin/main",
            foreign_platform_ci_failures=lambda _checks: [],
            main_flake_rerun=lambda *_args: False,
            ci_findings=lambda _pr, _round, head, _checks, _foreign=None, main=None: (
                calls.append(("finding", head, main)) or Path(temp.name) / "ci.md"
            ),
            log=lambda *_args: None,
            ledger=lambda **_kwargs: None,
            set_state=lambda *_args, **_kwargs: None,
        )
        ctx = SimpleNamespace(pc=pc, pr=759, counts={"rounds": 1}, head=None)
        return ctx, calls

    def test_new_main_is_folded_and_old_red_check_is_not_sent_to_fixer(self):
        ctx, calls = self.setup_case(folded=True)

        self.assertEqual(chain_steps.ci_red(ctx, {}), "not_red")
        self.assertEqual(ctx.head, FOLDED_HEAD)
        self.assertEqual([call[0] for call in calls], ["ci", "fold", "ci"])
        self.assertFalse(any(call[0] == "finding" for call in calls))

    def test_red_check_on_current_main_names_its_commit(self):
        ctx, calls = self.setup_case()

        self.assertEqual(chain_steps.ci_red(ctx, {}), "red")
        self.assertIn(("finding", HEAD, MAIN), calls)

    def test_fold_conflict_is_sent_to_fixer_as_conflict(self):
        ctx, calls = self.setup_case(conflict=True)

        self.assertEqual(chain_steps.ci_red(ctx, {}), "red")
        self.assertEqual([call[0] for call in calls], ["ci", "fold"])
        self.assertFalse(any(call[0] == "finding" for call in calls))


if __name__ == "__main__":
    unittest.main()
