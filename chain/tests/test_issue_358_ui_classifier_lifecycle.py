"""Sandbox failure classification needs the live worker path to prove an opened target."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_shared_worker_entry as entry

entry.SharedWorkerEntryTest.setUpClass()
pc = entry.SharedWorkerEntryTest.pc


class ClassifierLifecycle(unittest.TestCase):
    def test_ambiguous_shortened_path_is_not_classified_after_worktree_removal(self):
        verdict = (
            "FAIL\nhead h0\nFindings:\n"
            "- P2 none: THE shot - cannot be produced "
            "(EROFS: read-only file system, open '.../web/frontend/dist/assets/proof.png') "
            "- browser proof failed\n"
        )
        with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/frontend/dist",), ui_frontend_dir="")):
            blocked = pc.shot_blocked_by_sandbox(
                verdict,
                Path("/removed/ui-worktree"),
                ("web/frontend/dist", "/removed/worker/web/frontend/dist"),
            )
        self.assertFalse(blocked, "an ellipsis can hide an unrelated parent directory")

    def test_refused_child_link_is_not_classified_after_worker_removal(self):
        with tempfile.TemporaryDirectory() as temporary:
            worker = Path(temporary) / "worker-stage"
            build, source = worker / "web/dist", worker / "web/src/app.tsx"
            build.mkdir(parents=True)
            source.parent.mkdir(parents=True)
            source.write_text("source\n")
            escaped = build / "escape"
            escaped.symlink_to("../src/app.tsx")
            verdict = (
                "FAIL\nhead h0\nFindings:\n"
                f"- P2 none: THE shot - cannot be produced (EROFS: read-only file system, open '{escaped}') "
                "- browser proof failed\n"
            )
            shutil.rmtree(worker)
            with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/dist",), ui_frontend_dir="")):
                blocked = pc.shot_blocked_by_sandbox(
                    verdict,
                    Path(temporary) / "removed/ui-worktree",
                    ("web/dist", str(build)),
                )
        self.assertFalse(blocked, "a refused source-link write is not a failure in the build folder")


if __name__ == "__main__":
    unittest.main()
