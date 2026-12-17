"""Issue #32: repositories with no configured fragment directory do not require fragments.

Drive build_issue() through a temporary local Git repository. GitHub, network-shaped Git
commands, and the builder are stubbed; the build's actual commit and changed-file checks run.
"""
import fixture_config  # noqa: E402,I001
import gh_legacy  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="issue32-fragment--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_PYTHON"] = sys.executable
os.environ["KIT_WORK"] = str(TMP / "import-work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "import-wt")
loader = importlib.machinery.SourceFileLoader("prchain_issue32", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue32", loader))
loader.exec_module(pc)
gh_legacy.legacy(pc)  # its gh_json stubs answer the GitHub client too (#353)
pc.WORK.mkdir(parents=True, exist_ok=True)


def no_ruff_hook(*_args, **_kwargs):
    """This test covers fragment validation; the Ruff hook has its own tests."""


def no_ruff_findings(*_args, **_kwargs):
    return []


pc.install_hook = no_ruff_hook
pc.ruff_added = no_ruff_findings
pc.preflight_issue = lambda *_args, **_kwargs: "build"


def git(*args, cwd=None):
    return subprocess.run(("git", *map(str, args)), cwd=cwd, check=True, capture_output=True, text=True)


def run_build(number, fragment_dir, with_fragment=False):
    work = TMP / f"work-{number}"
    wt_root = TMP / f"wt-{number}"
    checkout = TMP / f"checkout-{number}"
    work.mkdir()
    checkout.mkdir()
    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Issue 32 test", cwd=checkout)
    git("config", "user.email", "issue32@example.invalid", cwd=checkout)
    (checkout / "README.md").write_text("base\n")
    git("add", "README.md", cwd=checkout)
    git("commit", "-m", "base", cwd=checkout)
    main = git("rev-parse", "HEAD", cwd=checkout).stdout.strip()
    git("update-ref", "refs/remotes/origin/main", main, cwd=checkout)
    wt_root.mkdir()

    pc.WORK, pc.WT_ROOT, pc.CHECKOUT = work, wt_root, checkout
    pc.CFG.fragment_dir = fragment_dir
    real_sh = pc.sh

    def fake_sh(*cmd, **kwargs):
        if cmd and cmd[0] == "gh":
            return subprocess.CompletedProcess(cmd, 0, "https://example.invalid/pull/123\n", "")
        if cmd and cmd[0] == "git":
            args = list(cmd)
            if "fetch" in args or "ls-remote" in args or "push" in args:
                return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_sh(*cmd, **kwargs)

    pc.sh = fake_sh
    pc.gh_json = lambda *args: ([] if args[:2] == ("pr", "list") else {
        "number": number, "title": "Issue 32 fixture", "body": "", "state": "OPEN"
    })

    def fake_run_agent(role, model, brief, agent_wt, outdir, key):
        (agent_wt / "src.py").write_text("value = 1\n")
        (agent_wt / f"test_issue_{number}.py").write_text("assert True\n")
        if with_fragment:
            fragment = agent_wt / fragment_dir / f"{number}.fixed.md"
            fragment.parent.mkdir(parents=True, exist_ok=True)
            fragment.write_text(f"- text (#{number})\n")
        git("add", "src.py", f"test_issue_{number}.py", *( [f"{fragment_dir}/{number}.fixed.md"] if with_fragment else []), cwd=agent_wt)
        git("commit", "-m", "build issue", cwd=agent_wt)
        (outdir / "build-report.md").write_text("BUILT\n")
        return {}

    pc.run_agent = fake_run_agent
    pc.run_chain = lambda pr, args: "stubbed"
    # build_issue builds only under a verified issue owner for this issue number
    pc.set_shared_owner(types.SimpleNamespace(
        kind="issue", number=number, supervisor=None, generation=number,
        snapshot=types.SimpleNamespace(record=types.SimpleNamespace(
            owned_branch_ref=f"refs/heads/fix/issue-{number}-fixture"))))
    try:
        result = pc.build_issue(number, type("Args", (), {"build_model": "stub"})())
        state = pc.json.loads((work / "issues" / str(number) / "STATE.json").read_text())
        return result, state.get("status"), state.get("why", "")
    finally:
        pc.sh = real_sh


results = []
for number, fragment_dir, with_fragment, label in (
    (3201, "", False, "empty fragment_dir allows code and test commit"),
    (3202, "changes", False, "configured fragment_dir still requires fragment"),
    (3203, "changes", True, "configured fragment with issue bullet is accepted"),
):
    result, status, why = run_build(number, fragment_dir, with_fragment)
    ok = status == "PR-OPENED" if number in (3201, 3203) else (
        status == "BUILD-FAILED" and "no changes/" in why
    )
    results.append(ok)
    print(("ok   " if ok else "FAIL ") + label + f" (status={status}, why={why!r}, result={result!r})")

shutil.rmtree(TMP, ignore_errors=True)
if not all(results):
    sys.exit(1)
print("PASS")
