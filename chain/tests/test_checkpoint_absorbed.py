"""A newer PR head may absorb a checkpoint without losing its saved edits."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps


class CheckpointAbsorbedTest(unittest.TestCase):
    def test_only_absorbed_changes_on_descendant_are_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            env = {**os.environ, "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True).strip()

            git("init", "-q")
            (repo / "space name").write_text("old")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            base_tree = git("rev-parse", "HEAD^{tree}")
            (repo / "space name").write_text("saved")
            git("add", ".")
            saved_tree = git("write-tree")
            git("commit", "-qm", "saved work")
            head = git("rev-parse", "HEAD")
            self.assertTrue(shared_steps._checkpoint_absorbed(repo, base, base_tree, saved_tree, head))
            self.assertTrue(shared_steps._checkpoint_absorbed(repo, base, saved_tree, saved_tree, head))
            (repo / "space name").write_text("other")
            git("add", ".")
            other_tree = git("write-tree")
            self.assertFalse(shared_steps._checkpoint_absorbed(repo, base, base_tree, other_tree, head))
            self.assertFalse(shared_steps._checkpoint_absorbed(repo, head, base_tree, saved_tree, base))
            self.assertFalse(shared_steps._checkpoint_absorbed(repo, base, base_tree, "bad-tree", head))


if __name__ == "__main__":
    unittest.main()
