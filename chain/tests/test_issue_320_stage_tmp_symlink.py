"""Stage temp directories must not follow a sibling symlink."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import make_stage_tmp

with tempfile.TemporaryDirectory() as scratch:
    base = Path(scratch).resolve()  # macOS: /var is a link to /private/var; make_stage_tmp returns resolved paths
    root = base / "worktrees"
    root.mkdir()
    stage = root / "stage"
    stage.mkdir()
    outside = base / "outside"
    outside.mkdir()
    tmp = root / "stage.tmp"

    for target in (outside, root, base / "missing"):
        tmp.symlink_to(target, target_is_directory=True)
        try:
            make_stage_tmp(stage, worktree_root=root)
        except (ValueError, OSError):
            pass
        else:
            raise AssertionError("stage temp symlink was accepted")
        assert tmp.is_symlink()
        tmp.unlink()

    assert make_stage_tmp(stage, worktree_root=root) == tmp
    assert make_stage_tmp(stage, worktree_root=root) == tmp
    (tmp / "old").write_text("old")
    assert make_stage_tmp(stage, fresh=True, worktree_root=root) == tmp
    assert not (tmp / "old").exists()
    tmp.rmdir()
    tmp.symlink_to(outside, target_is_directory=True)
    assert make_stage_tmp(stage, fresh=True, worktree_root=root) == tmp
    assert not tmp.is_symlink() and outside.is_dir()

print("PASS")
