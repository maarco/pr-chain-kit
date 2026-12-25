"""A build that made nothing starts its next try from today's main, not from the main of its first try (#840)."""
import fixture_config  # noqa: F401,I001
import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_issue_500_retry_leftover_branch as leftover

pc, git, BRANCH = leftover.pc, leftover.git, leftover.BRANCH


class SavedBase(unittest.TestCase):
    """Real git. The first try started from `old`; main has moved to `today` since."""

    def setUp(self):
        leftover.LeftoverBranch.setUp(self)
        git(self.checkout, "branch", "-D", BRANCH)
        self.old = git(self.checkout, "rev-parse", "main")
        git(self.checkout, "commit", "-q", "--allow-empty", "-m", "main moved on")
        git(self.checkout, "push", "-q", "origin", "main")
        self.today = git(self.checkout, "rev-parse", "main")

    def restored(self):
        folder = self.root / "wt/restored"
        git(self.checkout, "worktree", "add", "-q", "-b", BRANCH, str(folder), self.old)
        return folder

    def build(self, folder=None):
        """The main each stage worked on, and where the builder started."""
        issue = {"number": 701, "title": "Example", "body": "Report", "state": "OPEN"}
        owner = SimpleNamespace(kind="issue", number=701, supervisor=None, snapshot=SimpleNamespace(
            record=SimpleNamespace(owned_branch_ref=f"refs/heads/{BRANCH}")))
        seen = {}

        def preflight(n, a, directory, main, **kwargs):
            seen["reviewed"] = main
            return "build"

        def agent(role, model, brief, wt, directory, key):
            seen.update(local_input=(wt / "local-only.txt").read_text() if (wt / "local-only.txt").exists() else None,
                        started=git(wt, "rev-parse", "HEAD"), folder=wt, brief=brief.read_text())
            (directory / "build-report.md").write_text("BLOCKED needs a live device")
            return {"rc": 0, "secs": 100}

        with (patch.multiple(pc, WORK=self.root / "work", WT_ROOT=self.root / "wt", CHECKOUT=self.checkout,
                             STOPFILE=self.root / "STOP", NO_BUILD=self.root / "NO-BUILD", DRY=False, SHARED_OWNER=owner),
              patch.object(pc, "gh_json", side_effect=lambda *a: [] if a[:2] == ("pr", "list") else issue),
              patch.object(pc, "release"), patch.object(pc, "preflight_issue", side_effect=preflight),
              patch.object(pc, "run_agent", side_effect=agent), patch.object(pc, "ledger"),
              patch.object(pc, "post_issue_handoff_comment")):
            pc.build_issue(701, SimpleNamespace(build_model="stub"), restore_worktree=folder,
                           restore_state={"issue": {"branch": BRANCH, "base": self.old}, "saved_state": {"base": self.old}})
        state = json.loads(self.state.read_text())
        self.assertIn("started", seen, state["why"])
        return seen, state["base"]

    def test_a_retry_without_a_folder_uses_todays_main(self):
        seen, base = self.build()
        self.assertEqual((seen["reviewed"], seen["started"], base), (self.today, self.today, self.today))

    def test_a_restored_folder_without_work_uses_todays_main(self):
        seen, base = self.build(self.restored())
        self.assertEqual((seen["reviewed"], seen["started"], base), (self.today, self.today, self.today))

    def test_a_restored_commit_keeps_its_base(self):
        folder = self.restored()
        git(folder, "commit", "-q", "--allow-empty", "-m", "work")
        work = git(folder, "rev-parse", "HEAD")
        seen, base = self.build(folder)
        self.assertNotIn("reviewed", seen)
        self.assertEqual((seen["folder"], seen["started"], base), (folder.resolve(), work, self.old))

    def test_a_restored_changed_file_keeps_its_base(self):
        folder = self.restored()
        (folder / "half-done.py").write_text("x = 1\n")
        seen, base = self.build(folder)
        self.assertEqual((seen["folder"], seen["started"], base), (folder.resolve(), self.old, self.old))
        self.assertNotIn("reviewed", seen)

    def test_a_restored_ignored_file_keeps_its_base_and_content(self):
        folder = self.restored()
        exclude = self.checkout / ".git" / "info" / "exclude"
        exclude.write_text(exclude.read_text() + "\nlocal-only.txt\n")
        (folder / "local-only.txt").write_text("saved input\n")
        seen, base = self.build(folder)
        self.assertEqual((seen["local_input"], seen["started"], base), ("saved input\n", self.old, self.old))
        self.assertNotIn("reviewed", seen)

    def test_a_pushed_branch_keeps_its_base_and_is_reviewed_on_todays_main(self):
        tree = git(self.checkout, "rev-parse", f"{self.old}^{{tree}}")
        work = git(self.checkout, "commit-tree", tree, "-p", self.old, "-m", "pushed work")
        subprocess.run(["git", "-C", str(self.checkout), "push", "-q", "origin", f"{work}:refs/heads/{BRANCH}"], check=True)
        seen, base = self.build()
        self.assertEqual((seen["reviewed"], seen["started"], base), (self.today, work, self.old))


if __name__ == "__main__":
    unittest.main()
