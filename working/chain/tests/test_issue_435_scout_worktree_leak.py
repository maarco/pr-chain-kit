"""#435: a scout whose issue-list read fails still drops the worktree it made."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import os
import shutil
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="scout-leak-435-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")

loader = importlib.machinery.SourceFileLoader("prchain_scout_leak", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

made, dropped = [], []
pc.NO_BUILD = TMP / "NO_BUILD"
pc.DRY = False
pc.sh = lambda *cmd, **kw: types.SimpleNamespace(stdout="0" * 40 + "\n", stderr="", returncode=0)
pc.make_wt = lambda path, ref, branch=None: made.append(path)
pc.drop_wt = lambda path, force=False, quiet=False: dropped.append(path)


class FailingIssues:
    def issues(self, **kw):
        raise RuntimeError("more than 4 pages; not returning a partial list")


pc.gh_client = FailingIssues
try:
    pc.scout(types.SimpleNamespace(scout_model="local-test", scout_max=1))
except RuntimeError as exc:
    assert "more than 4 pages" in str(exc), exc
else:
    raise AssertionError("scout swallowed the issue-list failure")
assert len(made) == 1, made
assert dropped == made, f"scout left its worktree behind: made={made} dropped={dropped}"
print("ok")
