"""Configured-base runtime paths work when main differs and both branches contain slashes."""
import atexit
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="configured-base-runtime-"))
atexit.register(shutil.rmtree, TMP, True)

config_text = (ROOT / "chain/tests/test-config/config.json").read_text().replace(
    'default_branch = "main"', 'default_branch = "release/2026"'
)
config_path = TMP / "pr-chain.toml"
config_path.write_text(config_text)
os.environ["PR_CHAIN_CONFIG"] = str(config_path)
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")

loader = importlib.machinery.SourceFileLoader("prchain_configured_base", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
assert pc.CFG.branch == "release/2026"


def git(cwd, *args):
    result = subprocess.run(
        ["git", "-C", str(cwd), "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True, text=True,
    )
    return result.stdout.strip()


def commit(repo, path, content, message):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    git(repo, "add", path)
    git(repo, "commit", "-qm", message)


origin, seed, checkout = TMP / "origin.git", TMP / "seed", TMP / "checkout"
subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)], check=True)
subprocess.run(["git", "init", "-q", "--initial-branch=main", str(seed)], check=True)
git(seed, "config", "user.email", "test@example.invalid")
git(seed, "config", "user.name", "Configured Base Test")
git(seed, "remote", "add", "origin", str(origin))
commit(seed, "README.md", "root\n", "root")
commit(seed, "CHANGELOG.md", "base release\n", "changelog base")
git(seed, "push", "-qu", "origin", "main")

# The configured base diverges from main and changes a path the fixer must not own.
git(seed, "switch", "-qc", "release/2026")
commit(seed, "CHANGELOG.md", "release branch update\n", "release changelog")
commit(seed, "release-only.py", "release = True\n", "release branch change")
git(seed, "push", "-qu", "origin", "release/2026")
base_head = git(seed, "rev-parse", "HEAD")

git(seed, "switch", "-q", "main")
commit(seed, "main-only.py", "main = True\n", "main branch change")
git(seed, "push", "-qu", "origin", "main")
main_head = git(seed, "rev-parse", "HEAD")
assert base_head != main_head

# A nested PR branch starts from main, so folding the configured base makes a real merge commit.
git(seed, "switch", "-qc", "feature/nested/pr-fix", "main")
commit(seed, "feature.py", "feature = True\n", "PR change")
git(seed, "push", "-qu", "origin", "feature/nested/pr-fix")
old_head = git(seed, "rev-parse", "HEAD")
subprocess.run(["git", "clone", "-q", str(origin), str(checkout)], check=True)
pc.CHECKOUT = checkout

info = {"number": 12, "isCrossRepository": False, "headRefName": "feature/nested/pr-fix"}
assert pc.fetch(info) == base_head, "fetch selected main instead of the configured base"
assert git(checkout, "rev-parse", "origin/main") == main_head
assert git(checkout, "rev-parse", "origin/feature/nested/pr-fix") == old_head
assert pc.base_remote_ref() == "origin/release/2026"

# The normal scout command pins its detached checkout to the configured branch too.
scout_logs = []
pc.NO_BUILD = TMP / "NO_BUILD"
pc.log = scout_logs.append
pc.DRY = True
assert pc.scout(types.SimpleNamespace(scout_model="local-test", scout_max=1)) == "DRY"
pc.DRY = False
assert any("origin/release/2026" in line for line in scout_logs), scout_logs

# The CI-flake lookup asks GitHub for runs on the configured base branch.
run_queries = []
pc.gh_json = lambda *args: run_queries.append(args) or []
assert pc.main_failed_tests() == set()
assert any("--branch" in args and args[args.index("--branch") + 1] == "release/2026" for args in run_queries), run_queries

# Fold worktree recovery must start at the configured base commit.
train = TMP / "fold-train"
pc.heal_train(train)
assert git(train, "rev-parse", "HEAD") == base_head, "recovered fold worktree started from main"

# A configured-base merge is recognized as such even though main is divergent.
git(checkout, "checkout", "-q", "--detach", old_head)
git(checkout, "merge", "-q", "--no-edit", "origin/release/2026")
new_head = git(checkout, "rev-parse", "HEAD")
assert pc.main_only_move(old_head, new_head), "the configured-base merge was treated as a real PR push"

# Files brought in by the configured base are not attributed to the fixer.
changed = git(checkout, "diff", "--name-only", f"{old_head}..{new_head}").split()
assert "CHANGELOG.md" in changed, f"setup did not import the configured-base changelog: {changed}"
assert pc.own_delta(checkout, new_head, changed) == [], "configured-base files were attributed to the fixer"

# Generated instructions name the configured base branch as well as its pinned commit.
build_prompt = pc.render(
    "build.md", ISSUE=12, DIR=TMP, WT=checkout, BRANCH="feature/nested/pr-fix", MAIN=base_head,
    SCRATCH_HOME=TMP, PY=os.sys.executable, CALLS=20, CALLS_SOFT=18,
)
scout_prompt = pc.render(
    "scout.md", MAXISSUES=2, MAIN=base_head, WT=checkout, DIR=TMP, CALLS=20, CALLS_SOFT=18,
    SCRATCH_HOME=TMP, PY=os.sys.executable, SRC=checkout / "src",
)
assert "cut from release/2026" in build_prompt
assert "detached at release/2026" in scout_prompt
assert "{{BASE_BRANCH}}" not in build_prompt + scout_prompt

# The flow engine's generated conflict verdict gives the fixer the same configured ref.
fold_dir = TMP / "work" / "prs" / "12"
fold_dir.mkdir(parents=True, exist_ok=True)
stub = types.SimpleNamespace(
    WORK=TMP / "work", FoldResource=type("FoldResource", (RuntimeError,), {}), FoldRed=type("FoldRed", (RuntimeError,), {}),
    fold_or_red=lambda _pr: None, base_remote_ref=pc.base_remote_ref, CFG=pc.CFG,
    branch_head=lambda _info: old_head, pr_info=lambda _pr: {}, DRY=True,
    log=lambda _message: None, release=lambda _pr: None,
)
ctx = types.SimpleNamespace(pc=stub, pr=12, counts={"rounds": 1})
pc.chain_engine.chain_steps.fold_main(ctx, {})
conflict_brief = ctx.vp.read_text()
assert "branch conflicts with release/2026" in conflict_brief
assert "git merge origin/release/2026" in conflict_brief

print("test_configured_base_runtime: PASS (diverged base, nested branch, fold recovery, attribution, prompts)")
