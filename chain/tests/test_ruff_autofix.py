"""Finish-time Ruff safe fixes are committed when they clear added-line findings."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="ruff-autofix-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK=str(TMP / "work"),
    PR_CHAIN_WT_ROOT=str(TMP / "wt"),
)
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_ruff_autofix", str(ROOT / "bin/pr-chain"))
chain = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_ruff_autofix", loader))
loader.exec_module(chain)


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


worktree = TMP / "wt"
worktree.mkdir()
git(worktree, "init", "-q", "-b", "main")
(worktree / "sample.py").write_text("print('base')\n")
git(worktree, "add", "sample.py")
git(worktree, "commit", "-m", "base")
base = git(worktree, "rev-parse", "HEAD")
(worktree / "sample.py").write_text("import os\nprint('changed')\n")
git(worktree, "add", "sample.py")
git(worktree, "commit", "-m", "add unused import")
head = git(worktree, "rev-parse", "HEAD")

real_sh, real_ruff_added = chain.sh, chain.ruff_added
fix_commands = []


def fake_sh(*cmd, **kwargs):
    if "ruff" in cmd and "--fix" in cmd:
        fix_commands.append(cmd)
        (worktree / "sample.py").write_text("print('changed')\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    return real_sh(*cmd, **kwargs)


def fake_ruff_added(wt, _base, _head, _changed):
    if "import os" in (wt / "sample.py").read_text():
        return ["sample.py:1 F401 `os` imported but unused"]
    return []


chain.sh, chain.ruff_added = fake_sh, fake_ruff_added
try:
    fixed_head, findings = chain.autofix_ruff(worktree, base, head, ["sample.py"], 98)
finally:
    chain.sh, chain.ruff_added = real_sh, real_ruff_added

assert fix_commands and "--fix" in fix_commands[0], fix_commands
assert not findings, findings
assert fixed_head != head, "the safe fix was not committed"
assert git(worktree, "show", f"{fixed_head}:sample.py") == "print('changed')"
assert git(worktree, "status", "--porcelain").strip() == "", "auto-fix left an uncommitted change"
assert git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", fixed_head) == "sample.py"
print("test_ruff_autofix: PASS (F401 safe fix committed; worktree clean)")
