"""A build that was postponed before it began starts from today's main, whatever main its empty folder stands on (#1314)."""
import fixture_config  # noqa: F401,I001
import unittest
from unittest.mock import patch

import test_issue_840_saved_base as saved

git, BRANCH = saved.git, saved.BRANCH


class PostponedBuild(unittest.TestCase):
    """Real git. The first try saw `old`, a postponed one made its folder at `middle`, and main is at `today` now."""
    restored = saved.SavedBase.restored

    def setUp(self):
        saved.SavedBase.setUp(self)
        self.middle = self.today
        git(self.checkout, "commit", "-q", "--allow-empty", "-m", "main moved on again")
        git(self.checkout, "push", "-q", "origin", "main")
        self.today = git(self.checkout, "rev-parse", "main")

    def build(self, folder, noted):
        real = saved.pc.build_issue

        def with_note(*args, restore_state, **kwargs):
            return real(*args, restore_state={"issue": {"branch": BRANCH, "base": noted}, "saved_state": {"base": noted}}, **kwargs)

        with patch.object(saved.pc, "build_issue", with_note):
            return saved.SavedBase.build(self, folder)

    def assert_starts_today(self, seen, base):
        self.assertEqual((seen.get("reviewed"), seen["started"], base), (self.today, self.today, self.today))
        self.assertIn(self.today, seen["brief"])

    def test_a_clean_folder_newer_than_its_note_is_replaced(self):
        folder = self.restored()
        git(folder, "merge", "-q", "--ff-only", self.middle)
        self.assert_starts_today(*self.build(folder, self.old))

    def test_a_clean_folder_without_a_note_is_replaced(self):
        self.assert_starts_today(*self.build(self.restored(), None))

    def test_a_clean_folder_older_than_its_note_is_replaced(self):
        self.assert_starts_today(*self.build(self.restored(), self.today))

    def test_a_folder_at_todays_main_with_an_old_note_is_reviewed(self):
        folder = self.restored()
        git(folder, "merge", "-q", "--ff-only", self.today)
        self.assert_starts_today(*self.build(folder, self.old))

    def test_work_on_a_newer_main_is_kept(self):
        folder = self.restored()
        git(folder, "merge", "-q", "--ff-only", self.middle)
        git(folder, "commit", "-q", "--allow-empty", "-m", "work")
        work = git(folder, "rev-parse", "HEAD")
        seen, base = self.build(folder, self.middle)
        self.assertNotIn("reviewed", seen)
        self.assertEqual((seen["folder"], seen["started"], base), (folder.resolve(), work, self.middle))

    def test_a_changed_file_is_kept(self):
        folder = self.restored()
        (folder / "half-done.py").write_text("x = 1\n")
        seen, _ = self.build(folder, self.old)
        self.assertNotIn("reviewed", seen)
        self.assertEqual((seen["folder"], (folder / "half-done.py").read_text()), (folder.resolve(), "x = 1\n"))


if __name__ == "__main__":
    unittest.main()
