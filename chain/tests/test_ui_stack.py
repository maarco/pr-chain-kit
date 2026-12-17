"""Worktree cleanup preserves real changes and drops a build stamp alone."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="drop-wt-") as tmp:
    tmp = Path(tmp)
    repo = tmp / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True)
    git("init", "-q")
    stamp = Path("packages/web/frontend/package.json")
    (repo / stamp).parent.mkdir(parents=True)
    (repo / stamp).write_text("original")
    (repo / "other.txt").write_text("original")
    git("add", ".")
    git("commit", "-qm", "initial")
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"),
                      PR_CHAIN_WT_ROOT=str(tmp / "worktrees"))
    loader = importlib.machinery.SourceFileLoader("prchain_test", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_test", loader))
    loader.exec_module(pc)
    pc.CHECKOUT = repo
    pc.log = lambda message: None
    for case in ("stamp", "dirty", "untracked", "clean"):
        wt = tmp / "worktrees" / case
        wt.parent.mkdir(exist_ok=True)
        git("worktree", "add", "-q", "--detach", str(wt), "HEAD")
        if case in ("stamp", "dirty"):
            (wt / stamp).write_text("modified")
        if case == "dirty":
            (wt / "other.txt").write_text("modified")
        if case == "untracked":
            (wt / "untracked.txt").write_text("new")
        pc.drop_wt(wt)
        assert wt.exists() == (case in ("dirty", "untracked")), case
        if wt.exists():
            assert (wt / ("other.txt" if case == "dirty" else "untracked.txt")).read_text() in ("modified", "new")
print("worktree cleanup checks passed")
