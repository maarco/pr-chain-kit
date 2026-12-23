"""#733: choosing an issue makes no GitHub call for each issue whose build once ended "cannot reproduce"."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue733_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = pc.chain_engine.shared_steps


class IssueViewCalls(unittest.TestCase):
    def choose(self, edited=()):
        """Choose among five old "cannot reproduce" failures; return the eligible numbers and the `gh issue view` calls."""
        failed_at = time.time() - 10 * 24 * 3600
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        calls, self.git_calls = [], []

        def gh_json(*args, **_kwargs):
            calls.append(args)
            return {"updatedAt": time.strftime(stamp, time.gmtime(failed_at - 60))}

        def git(*args, **_kwargs):
            self.git_calls.append(args)
            return SimpleNamespace(stdout=f"{'a' * 40}\trefs/heads/{pc.CFG.branch}\n")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            rows = []
            for number in range(1, 6):
                state = work / "issues" / str(number) / "STATE.json"
                state.parent.mkdir(parents=True)
                state.write_text(json.dumps({
                    "status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce", "base": "a" * 40,
                    "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(failed_at))}))
                updated = failed_at + (3600 if number in edited else -60)
                rows.append({"number": number, "labels": [{"name": "ready"}], "assignees": [],
                             "updatedAt": time.strftime(stamp, time.gmtime(updated))})
            nodes = {"shared_pick_issue": {"settings": {"eligible_labels": ["ready"], "blocked_labels": []}}}
            ctx = SimpleNamespace(
                pc=pc.chain_engine.Live(vars(pc)),
                shared=SimpleNamespace(workflow={"nodes": nodes}, config={}))
            with (
                patch.object(pc, "WORK", work), patch.object(pc, "CLAIMS", work / "claims"),
                patch.object(pc, "sh", side_effect=git), patch.object(pc, "gh_json", side_effect=gh_json),
                patch.object(pc, "excluded_issues", return_value={}), patch.object(pc, "build_history", return_value={}),
                patch.object(shared_steps, "_settings", side_effect=lambda _ctx, node: nodes.get(node, {}).get("settings", {})),
                patch.object(shared_steps, "_native_dependency_counts", return_value={}),
                patch.object(shared_steps, "_open_native_blocker_count", return_value=0),
            ):
                eligible = [issue["number"] for issue in shared_steps._eligible_issues(ctx, [], rows)]
        return eligible, [args for args in calls if args[:2] == ("issue", "view")]

    def test_old_failures_cost_no_call_each(self):
        self.assertEqual(self.choose(), ([], []))

    def test_old_failures_ask_for_the_base_branch_once_together(self):
        """#731: every one of them compares its base with the branch; the answer is the same for the whole pass."""
        pc._BASE_HEAD[:] = [0.0, ""]
        with patch.object(pc.gh_line, "setting", side_effect=lambda name: 60 if name == "gh_shared_read_seconds" else 1):
            self.assertEqual(self.choose(), ([], []))
        self.assertEqual(len([args for args in self.git_calls if "ls-remote" in args]), 1)

    def test_an_issue_edited_after_its_failure_is_chosen_again(self):
        self.assertEqual(self.choose(edited=(3,)), ([3], []))


if __name__ == "__main__":
    unittest.main()
