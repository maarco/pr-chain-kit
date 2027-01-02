"""What pr-chain itself writes on an issue does not make its pre-build review old (#1307)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("own_comments", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

HEARTBEAT = ("worker heartbeat 2 on issue #34\n\nEnvironment `e1` · run `r1`\n\n<!-- pr-chain-event:" + "a" * 64 + " -->")
HANDOFF = ("<!-- pr-chain:issue-handoff -->\n"
           "**`pr-chain` stopped on this issue (`BLOCKED`)**\n\n"
           "- **Actor:** `pr-chain` issue builder (`BLOCKED`)\n"
           "- **Status change:** `BUILD-FAILED` -> `BLOCKED`\n"
           "- **Why:** waiting for a fix\n"
           "- **Next step:** retry\n\n<!-- pr-chain:comment-end -->")


class OwnComments(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.writes = Path(folder.name), []

    def review(self, outcome, change, comments=None):
        """The route of one review while `change` happens to the issue on GitHub."""
        issue = {"number": 34, "title": "Title", "body": "Text", "state": "OPEN", "updatedAt": "before",
                 "labels": [{"name": "bug"}, {"name": "pr-chain/claim"}],
                 "comments": comments if comments is not None else [{"id": 1, "body": "First."}]}
        decision = {"outcome": outcome, "explanation": "Read it.", "evidence": [{"reference": "x.py", "finding": "Seen."}],
                    "unverified": [], "related_issue": None, "related_pr": None, "comment": "Text."}

        def github(*args):
            if args[:2] != ("issue", "view"):
                return [[]]
            asked = args[args.index("--json") + 1].split(",")
            return json.loads(json.dumps({key: issue[key] for key in asked}))  # only what was asked for, like gh

        def agent(_role, _model, _brief, _cwd, out, _issue):
            (out / "decision.json").write_text(json.dumps(decision))
            change(issue)
            issue["updatedAt"] = "after"
            return {"rc": 0}

        def command(*args, **_more):
            if args[0] == "gh":
                self.writes.append(args[2])
            return SimpleNamespace(returncode=0, stdout="base\trefs/heads/main\n", stderr="")

        with patch.multiple(
            pc, gh_json=github, sh=command, run_agent=agent, CHECKOUT=self.root, WORK=self.root,
            WT_ROOT=self.root / "wt", STOPFILE=self.root / "STOP", NO_BUILD=self.root / "NO-BUILD",
            make_wt=lambda path, *_args, **_kwargs: path.mkdir(parents=True),
            drop_wt=lambda path, *_args, **_kwargs: shutil.rmtree(path, ignore_errors=True),
        ), patch.object(pc.config, "prompt_file", return_value=ROOT / "chain/prompts/issue-preflight.md"):
            return pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), self.root, "base")

    def test_its_own_comment_and_label_do_not_throw_the_answer_away(self):
        def heartbeat(issue):
            issue["comments"].append({"id": 2, "author": {"login": "bot"}, "body": HEARTBEAT})
            issue["labels"][1]["name"] = "pr-chain/build"

        self.assertEqual(self.review("BUILD", heartbeat), "build")
        self.assertEqual(self.review("CLOSE_FIXED", heartbeat), "closed")

    def test_edit_inside_its_own_chain_comment_asks_for_a_new_review(self):
        def edit(issue):
            issue["comments"][0]["body"] = HANDOFF.replace("waiting for a fix", "waiting for a fix; new evidence")

        original = [{"id": 41, "author": {"login": "bot"}, "body": HANDOFF}]
        self.assertEqual(self.review("BUILD", edit, comments=original), "retry")

    def test_another_persons_comment_cannot_impersonate_a_chain_comment(self):
        def copy_chain_comment(issue):
            issue["comments"].append({"id": 42, "author": {"login": "someone"}, "body": HANDOFF})

        for outcome in ("BUILD", "CLOSE_FIXED"):
            self.assertEqual(self.review(outcome, copy_chain_comment), "retry")

    def test_a_change_by_somebody_else_still_asks_for_a_new_review(self):
        changes = {
            "title": lambda issue: issue.update(title="Other"),
            "text": lambda issue: issue.update(body="Other"),
            "label": lambda issue: issue["labels"].append({"name": "status/blocked"}),
            "comment": lambda issue: issue["comments"].append({"body": "Please wait."}),
            "comment quoting chain marker": lambda issue: issue["comments"].append(
                {"body": "A human quoted <!-- pr-chain: in a note."}),
            "comment starting with chain marker": lambda issue: issue["comments"].append(
                {"body": "<!-- pr-chain: human reply -->Please pause the build."}),
            "edited comment": lambda issue: issue["comments"][0].update(body="Second."),
            "agent note": lambda issue: issue["comments"].append({"body": "<!-- agent-note -->\nNew facts."}),
        }
        for name, change in changes.items():
            for outcome in ("BUILD", "CLOSE_FIXED"):
                with self.subTest(name, outcome=outcome):
                    self.assertEqual(self.review(outcome, change), "retry")
        self.assertEqual(self.writes, [])

    def test_the_chain_issue_handoff_comment_is_still_ignored(self):
        body = ("<!-- pr-chain:issue-handoff -->\n"
                "**`pr-chain` stopped on this issue (`BLOCKED`)**\n\n"
                "- **Actor:** `pr-chain` issue builder (`BLOCKED`)\n"
                "- **Status change:** `BUILD-FAILED` -> `BLOCKED`\n"
                "- **Why:** waiting for a fix\n"
                "- **Next step:** retry\n")

        self.assertTrue(pc.chain_wrote(body))

    def test_human_feedback_appended_to_issue_handoff_is_review_relevant(self):
        body = ("<!-- pr-chain:issue-handoff -->\n"
                "**`pr-chain` stopped on this issue (`BLOCKED`)**\n\n"
                "- **Actor:** `pr-chain` issue builder (`BLOCKED`)\n"
                "- **Status change:** `BUILD-FAILED` -> `BLOCKED`\n"
                "- **Why:** waiting for a fix\n"
                "- **Next step:** Address the blocker above (or clarify the issue), then clear the stopped state or run `pr-chain issue 34` to retry.\n")
        before = {"title": "T", "body": "B", "labels": [], "comments": [{"body": body}]}
        after = {**before, "comments": [{"body": body + "\nHuman note: please pause; I added new evidence."}]}

        self.assertNotEqual(pc.issue_said(after), pc.issue_said(before))

    def test_feedback_after_chain_comment_end_marker_is_review_relevant(self):
        body = ("<!-- pr-chain:issue-handoff -->\n"
                "**`pr-chain` stopped on this issue (`BLOCKED`)**\n\n"
                "- **Actor:** `pr-chain` issue builder (`BLOCKED`)\n"
                "- **Status change:** `BUILD-FAILED` -> `BLOCKED`\n"
                "- **Why:** waiting for a fix\n"
                "- **Next step:** Address the blocker above (or clarify the issue), then clear the stopped state or run `pr-chain issue 34` to retry.\n"
                "\n<!-- pr-chain:comment-end -->")

        self.assertTrue(pc.chain_wrote(body))
        self.assertFalse(pc.chain_wrote(body + "\nHuman note: please pause; I added new evidence."))

    def test_chain_needs_person_comment_with_final_newline_is_recognized(self):
        body = ("<!-- pr-chain:needs-person -->\n"
                "**`pr-chain` applied `pr-chain/needs-person`**\n\n"
                "- **Added by:** `pr-chain` (`BLOCKED`)\n"
                "- **Label change:** `none` -> `pr-chain/needs-person`\n"
                "- **Head:** `0123456789ab`\n"
                "- **Why:** issue needs a person\n"
                "- **Next step:** Review the stop reason above and take action, then remove `pr-chain/needs-person` to let the chain retry with fresh counters.\n\n"
                "<!-- pr-chain:comment-end -->\n")

        self.assertTrue(pc.chain_wrote(body))
        self.assertFalse(pc.chain_wrote(body + "Human note: please pause."))


if __name__ == "__main__":
    unittest.main()
