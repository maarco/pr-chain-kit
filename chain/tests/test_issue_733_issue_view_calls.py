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
    def choose(self, edited=(), saved_text=False, moved=False, passes=1):
        """Choose among five old "cannot reproduce" failures; return the eligible numbers and the `gh issue view` calls of
        the last pass. edited: these were edited just before it. saved_text: the failure keeps the text of its issue.
        moved: the base branch is at another commit."""
        failed_at = time.time() - 10 * 24 * 3600
        calls, self.git_calls, changed = [], [], []

        def issue(number):
            """The issue as GitHub has it now."""
            updated = failed_at + (3600 if number in changed else -60)
            return {"title": "Example", "body": "Edited report" if number in changed else "Report",
                    "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(updated))}

        def gh_json(*args, **_kwargs):
            calls.append(args)
            return issue(int(args[2]))

        def git(*args, **_kwargs):
            self.git_calls.append(args)
            return SimpleNamespace(stdout=f"{('b' if moved else 'a') * 40}\trefs/heads/{pc.CFG.branch}\n")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in range(1, 6):
                state = work / "issues" / str(number) / "STATE.json"
                state.parent.mkdir(parents=True)
                state.write_text(json.dumps({
                    "status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce", "base": "a" * 40,
                    "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(failed_at)),
                    **({"issue_fingerprint": pc.issue_fingerprint(issue(number))} if saved_text else {})}))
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
                for n in range(passes):
                    calls.clear()
                    changed[:] = edited if n == passes - 1 else ()
                    rows = [{"number": number, "labels": [{"name": "ready"}], "assignees": [],
                             "updatedAt": issue(number)["updatedAt"]} for number in range(1, 6)]  # the list has no text
                    eligible = [row["number"] for row in shared_steps._eligible_issues(ctx, [], rows)]
        return eligible, [args for args in calls if args[:2] == ("issue", "view")]

    def test_old_failures_cost_no_call_each(self):
        self.assertEqual(self.choose(), ([], []))

    def test_old_failures_ask_for_the_base_branch_once_together(self):
        """#731: every one of them compares its base with the branch; the answer is the same for the whole pass. The next
        pass asks again, for the branch may have moved."""
        for _pass in range(2):
            self.assertEqual(self.choose(), ([], []))
            self.assertEqual(len([args for args in self.git_calls if "ls-remote" in args]), 1)

    def test_old_failures_with_a_saved_text_are_read_once(self):
        """#731: a pass compares the text of every such issue with the one at its failure. GitHub moves updatedAt with
        every edit, so an issue is read again only when the list names another time."""
        for moved in (False, True):
            for passes, edited, want in ((1, (), ([], list("12345"))), (2, (), ([], [])), (2, (3,), ([3], ["3"]))):
                with self.subTest(moved=moved, passes=passes, edited=edited):
                    chosen, reads = self.choose(edited, saved_text=True, moved=moved, passes=passes)
                    self.assertEqual((chosen, [args[2] for args in reads]), want)

    def test_an_issue_that_was_updated_just_now_is_read_again(self):
        """updatedAt has whole seconds: a second edit in the same second does not show in it."""
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        answers = [{"title": "Example", "body": body, "updatedAt": now} for body in ("first", "second")]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "issues/7").mkdir(parents=True)
            with patch.object(pc, "WORK", Path(tmp)), patch.object(pc, "gh_json", side_effect=answers):
                self.assertEqual([pc.issue_text(7, now)["body"] for _ in answers], ["first", "second"])

    def test_an_issue_edited_after_its_failure_is_chosen_again(self):
        self.assertEqual(self.choose(edited=(3,)), ([3], []))


if __name__ == "__main__":
    unittest.main()
