"""Issue-branch reconciliation uses exact GitHub and Git ref identities, without network access."""

from __future__ import annotations
import fixture_config  # noqa: E402,I001

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(fixture_config.path())
REPO = "fixture/example"
ISSUE = 34
BRANCH = "fix/issue-34-recovery"
HEAD = "a" * 40


def pr_row(*, number=101, state="OPEN", branch=BRANCH, head=HEAD, head_repo=REPO,
           issue=ISSUE, issue_repo=REPO, base="main", cross=False):
    return {
        "number": number,
        "state": state,
        "headRefName": branch,
        "headRefOid": head,
        "headRepository": {"nameWithOwner": head_repo} if head_repo else None,
        "headRepositoryOwner": {"login": head_repo.split("/", 1)[0]} if head_repo else None,
        "isCrossRepository": cross,
        "baseRefName": base,
        "closingIssuesReferences": [
            {"number": issue, "repository": {"nameWithOwner": issue_repo}}
        ] if issue is not None else [],
        "url": f"https://github.com/{REPO}/pull/{number}",
        "title": "fixture PR",
        "body": "Fixes #34",
        "author": {"login": "fixture"},
    }


def child_case(case: str, root: Path) -> None:
    checkout = root / "checkout"
    checkout.mkdir()
    os.environ.update(
        PR_CHAIN_CONFIG=str(CONFIG),
        KIT_REPO=REPO,
        KIT_CHECKOUT=str(checkout),
        KIT_WORK=str(root / "work"),
        PR_CHAIN_WT_ROOT=str(root / "worktrees"),
        PR_CHAIN_STATE_DIR=str(root / "state"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    sys.path.insert(0, str(ROOT / "chain"))
    import importlib.machinery
    import importlib.util
    from types import SimpleNamespace

    loader = importlib.machinery.SourceFileLoader("prchain_branch_reconcile_test", str(ROOT / "bin" / "pr-chain"))
    spec = importlib.util.spec_from_loader("prchain_branch_reconcile_test", loader)
    pc = importlib.util.module_from_spec(spec)
    loader.exec_module(pc)

    owner = SimpleNamespace(
        kind="issue",
        number=ISSUE,
        generation="test-generation",
        snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref=f"refs/heads/{BRANCH}")),
    )
    pc.set_shared_owner(owner)

    if case == "origin-unavailable":
        import shared_steps

        pc.gh_json = lambda *_: {"number": ISSUE, "state": "OPEN"}
        pc.gh_client = lambda: SimpleNamespace(prs=lambda **_: [])
        ctx = SimpleNamespace(pc=pc, shared=SimpleNamespace(owner=owner, verified=True))
        # The checkout has no .git or origin. An empty stdout from ls-remote here
        # must not admit a new build on what could be an existing remote branch.
        assert shared_steps.shared_reconcile(ctx, {}) == "unknown"
        assert "ls-remote" in ctx.why, ctx.why
        return

    if case == "changed-before-handoff":
        listed = pr_row()
        pc.is_our_author = lambda login: login == "fixture"

        def list_prs(**kwargs):
            assert kwargs["max_age"] == 0 and kwargs["fresh_links"]
            return [listed]

        pc.gh_client = lambda: SimpleNamespace(prs=list_prs)
        fresh = listed

        def read_pr(*args):
            assert args[:5] == ("pr", "view", "101", "-R", REPO)
            return fresh

        pc.gh_json = read_pr
        assert pc.shared_existing_issue_pr(ISSUE) == fresh
        for change in ({"number": 102}, {"baseRefName": "other"}, {"isCrossRepository": True},
                       {"isCrossRepository": None}, {"state": "CLOSED"}, {"author": {"login": "visitor"}},
                       {"headRefOid": ""}, {"closingIssuesReferences": [], "headRefName": "fix/new", "body": ""}):
            fresh = {**listed, **change}
            try:
                pc.shared_existing_issue_pr(ISSUE)
            except RuntimeError:
                continue
            raise AssertionError(f"stale PR listing admitted an invalid handoff: {change}")
        return

    if case == "open":
        rows, fresh = [pr_row()], pr_row()
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = fresh
    elif case == "closed":
        rows, fresh = [pr_row(state="CLOSED")], None
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "closed"
    elif case == "issue-340":
        rows, fresh = [pr_row(issue=340, issue_repo=REPO)], None
        rows[0]["title"], rows[0]["body"] = "follow-up #340", "Fixes #340"
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "unknown"
    elif case == "fork":
        rows, fresh = [pr_row(head_repo="other/fork", issue_repo="other/fork", cross=True)], None
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "no-pr"
    elif case == "head-mismatch":
        rows, fresh = [pr_row(head="b" * 40)], None
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "unknown"
    elif case == "issue-repository-mismatch":
        rows, fresh = [pr_row(issue_repo="other/repo")], None
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "unknown"
    elif case == "branch-prefix":
        rows, fresh = [pr_row(branch=BRANCH + "-suffix")], None
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "no-pr"
    elif case == "list-error":
        rows, fresh = None, None
        ref = f"{HEAD}\trefs/heads/{BRANCH}\n"
        expected = "unknown"
    elif case == "ref-error":
        rows, fresh = [], None
        ref = ""
        expected = "unknown"
    elif case == "missing-ref":
        rows, fresh = [], None
        ref = ""
        expected = "none"
    else:
        raise AssertionError(case)

    api_calls = []

    def gh_json(*args):
        api_calls.append(args)
        if args[:2] == ("pr", "list"):
            if expected == "unknown" and case == "list-error":
                raise RuntimeError("fixture GitHub read failed")
            return rows
        if args[:2] == ("pr", "view"):
            return fresh
        raise AssertionError(f"unexpected GitHub read: {args!r}")

    ref_returncode = 1 if case == "ref-error" else 0

    def sh(*args, **_kwargs):
        if args[:2] != ("git", "-C") or "ls-remote" not in args:
            raise AssertionError(f"unexpected subprocess read: {args!r}")
        command = api_calls[0]
        assert command[:2] == ("pr", "list"), command
        assert "--head" in command and command[command.index("--head") + 1] == BRANCH, command
        assert f"{REPO.split('/', 1)[0]}:{BRANCH}" not in command
        assert args[-1] == f"refs/heads/{BRANCH}", args
        return subprocess.CompletedProcess(args, ref_returncode, ref, "fixture ls-remote error" if ref_returncode else "")

    pc.gh_json = gh_json
    pc.sh = sh
    if expected == "unknown":
        try:
            pc.reconcile_issue_branch(ISSUE, BRANCH)
        except RuntimeError:
            return
        raise AssertionError("ambiguous or failed reconciliation was treated as no PR")
    result = pc.reconcile_issue_branch(ISSUE, BRANCH)
    if expected == "closed":
        assert result["closed"] is True and result["number"] == 101, result
    elif expected == "no-pr":
        assert result["no_pr"] is True and result["head"] == HEAD, result
    elif expected == "none":
        assert result is None, result
    else:
        assert result == expected, result
        assert len(api_calls) == 2 and api_calls[1][:2] == ("pr", "view"), api_calls


class SharedBranchReconcileTests(unittest.TestCase):
    def run_case(self, case):
        with tempfile.TemporaryDirectory(prefix=f"shared-branch-{case}-") as directory:
            root = Path(directory)
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", case, str(root)],
                cwd=ROOT,
                env=os.environ.copy(),
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)

    def test_open_pr_requires_exact_repo_branch_head_and_issue_link(self):
        self.run_case("open")

    def test_closed_pr_on_the_exact_generation_branch_is_detected(self):
        self.run_case("closed")

    def test_issue_340_is_not_a_link_to_issue_34(self):
        self.run_case("issue-340")

    def test_fork_pr_and_branch_prefix_are_not_same_repo_matches(self):
        self.run_case("fork")
        self.run_case("branch-prefix")

    def test_changed_head_and_wrong_issue_repository_remain_unknown(self):
        self.run_case("head-mismatch")
        self.run_case("issue-repository-mismatch")

    def test_failed_github_or_ls_remote_reads_remain_unknown(self):
        self.run_case("list-error")
        self.run_case("ref-error")
        self.run_case("origin-unavailable")

    def test_matching_issue_in_a_listing_requires_fresh_pr_identity(self):
        self.run_case("changed-before-handoff")

    def test_successful_empty_branch_read_is_distinct_from_a_failed_read(self):
        self.run_case("missing-ref")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child_case(sys.argv[2], Path(sys.argv[3]))
    else:
        unittest.main()
