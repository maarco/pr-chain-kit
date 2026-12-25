"""An issue retry is not refused because of the chain's own old branch, and the stop reason survives (#500)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
_tmp = tempfile.TemporaryDirectory(prefix="issue-500-")
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = _tmp.name
os.environ["PR_CHAIN_WT_ROOT"] = str(Path(_tmp.name) / "wt")
loader = importlib.machinery.SourceFileLoader("pc_500", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = importlib.import_module("shared_steps")

BRANCH = "fix/issue-701-example"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True).stdout.strip()


class LeftoverBranch(unittest.TestCase):
    """Real git: an origin, the chain's checkout, and the branch an earlier attempt left there."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / "checkout"
        origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.checkout)], check=True)
        git(self.checkout, "commit", "-q", "--allow-empty", "-m", "base")
        git(self.checkout, "remote", "add", "origin", str(origin))
        git(self.checkout, "push", "-q", "origin", "main")
        git(self.checkout, "branch", BRANCH)
        self.state = self.root / "work/issues/701/STATE.json"
        self.state.parent.mkdir(parents=True)
        self.state.write_text(json.dumps({
            "status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce", "base": "a" * 40,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(1000)), "issue_fingerprint": "old"}))

    def build(self):
        issue = {"number": 701, "title": "Example", "body": "Report", "state": "OPEN"}
        owner = SimpleNamespace(kind="issue", number=701, supervisor=None, snapshot=SimpleNamespace(
            record=SimpleNamespace(owned_branch_ref=f"refs/heads/{BRANCH}")))
        self.started = []

        def agent(role, model, brief, wt, directory, key):
            self.started.append(role)
            (directory / "build-report.md").write_text("BLOCKED needs a live device")
            return {"rc": 0, "secs": 100}

        with (patch.multiple(pc, WORK=self.root / "work", WT_ROOT=self.root / "wt", CHECKOUT=self.checkout,
                             STOPFILE=self.root / "STOP", NO_BUILD=self.root / "NO-BUILD", DRY=False,
                             SHARED_OWNER=owner),
              patch.object(pc, "gh_json", side_effect=lambda *a: [] if a[:2] == ("pr", "list") else issue),
              patch.object(pc, "release"), patch.object(pc, "preflight_issue", return_value="build"),
              patch.object(pc, "run_agent", side_effect=agent), patch.object(pc, "ledger"),
              patch.object(pc, "post_issue_handoff_comment")):
            return pc.build_issue(701, SimpleNamespace(build_model="stub"))

    def why(self):
        return json.loads(self.state.read_text())["why"]

    def kept(self):
        return git(self.checkout, "for-each-ref", "--format=%(objectname)", "refs/pr-chain/kept").split()

    def test_an_empty_leftover_branch_does_not_stop_the_retry(self):
        self.build()
        self.assertEqual(self.started, ["build"], self.why())
        self.assertEqual(self.why(), "builder said: BLOCKED needs a live device")
        self.assertEqual(self.kept(), [])

    def test_commits_on_the_leftover_branch_are_kept(self):
        tree = git(self.checkout, "rev-parse", "main^{tree}")
        old = git(self.checkout, "commit-tree", tree, "-p", "main", "-m", "earlier attempt")
        git(self.checkout, "update-ref", f"refs/heads/{BRANCH}", old)
        self.build()
        self.assertEqual(self.started, ["build"], self.why())
        self.assertEqual(self.kept(), [old])

    def test_an_unowned_branch_is_not_repointed(self):
        tree = git(self.checkout, "rev-parse", "main^{tree}")
        user_commit = git(self.checkout, "commit-tree", tree, "-p", "main", "-m", "manual local work")
        git(self.checkout, "update-ref", f"refs/heads/{BRANCH}", user_commit)
        self.build()
        self.assertEqual(self.started, ["build"], self.why())
        self.assertEqual(git(self.checkout, "rev-parse", f"refs/heads/{BRANCH}"), user_commit)

    def test_a_branch_open_in_another_folder_is_left_alone(self):
        other = self.root / "someone"
        git(self.checkout, "worktree", "add", "-q", str(other), BRANCH)
        branch_tip = git(self.checkout, "rev-parse", f"refs/heads/{BRANCH}")
        self.assertEqual(self.build(), "BUILD-FAILED")
        self.assertEqual(self.started, ["build"])
        self.assertEqual(self.why(), "builder said: BLOCKED needs a live device")
        self.assertEqual(git(other, "branch", "--show-current"), BRANCH)
        self.assertEqual(git(self.checkout, "rev-parse", f"refs/heads/{BRANCH}"), branch_tip)


class StopReason(unittest.TestCase):
    """The end of the shared run writes ctx.why over the saved reason, so ctx.why must carry that reason."""

    def ctx(self, root, result, saved):
        def build_issue(n, a, **kw):
            path = root / "issues" / str(n) / "STATE.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(saved))
            return result
        host = SimpleNamespace(STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD", BUILD_ERROR_COOLDOWN=60,
                               WORK=root, build_issue=build_issue)
        return SimpleNamespace(pc=host, a=None, why="", shared=SimpleNamespace(
            verified=True, owner=SimpleNamespace(kind="issue", number=701)))

    def why(self, result, saved):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self.ctx(Path(tmp), result, saved)
            return shared_steps.shared_build(ctx, {}), ctx.why

    def test_the_builders_reason_survives(self):
        reason = "builder said: BLOCKED cannot reproduce"
        self.assertEqual(self.why("BUILD-FAILED", {"status": "BUILD-FAILED", "why": reason}), ("failed", reason))

    def test_a_build_error_keeps_its_reason(self):
        reason = "builder said: NO-REPORT"
        self.assertEqual(self.why("BUILD-ERROR", {"status": "BUILD-ERROR", "why": reason}), ("build_error", reason))

    def test_a_reason_from_another_end_is_not_used(self):
        self.assertEqual(self.why("BUILD-FAILED", {"status": "BUILD-ERROR", "why": "old"}), ("failed", "BUILD-FAILED"))


if __name__ == "__main__":
    unittest.main()
