"""#824: a fixer that solves one finding and ends BLOCKED on another keeps its finished commits: they are checked and pushed
like any fix, and the next reviewer gets the reason. Real git repositories; no agent and no GitHub."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
chain_steps = importlib.import_module("chain_steps")

PR = 824
BLOCKED = "BLOCKED second finding needs a decision"


class BlockedFixerCommits(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue824-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(self.root / "work"))
        loader = importlib.machinery.SourceFileLoader("pc824", str(ROOT / "bin/pr-chain"))
        pc = self.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        self.wt = self.root / "wt"
        subprocess.run(["git", "init", "-q", "--bare", str(self.root / "origin.git")], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.wt)], check=True)
        for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.git("remote", "add", "origin", str(self.root / "origin.git"))
        self.commit("app.py", "one = 1\n", "base")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-qb", "pr")
        self.head = self.commit("app.py", "one = 2\n", "the pull request")
        self.git("push", "-q", "origin", "pr")
        self.git("fetch", "-q", "origin")
        self.rows = []
        pc.wt_for = lambda _directory: self.wt
        pc.drop_wt = lambda _worktree: None
        pc.ruff_added = lambda *_args: []
        pc.ledger = lambda **row: self.rows.append(row)
        pc.pr_info = lambda _pr: {"state": "OPEN", "isCrossRepository": False, "headRefName": "pr"}
        pc.branch_head = lambda _info: self.remote()
        checked_sh = pc.sh

        def sh(*args, **options):  # a real push needs a claim; here it goes straight to the scratch remote
            if args[0] == "git" and "push" in args:
                return subprocess.run(args, check=False, capture_output=True, text=True)
            return checked_sh(*args, **options)

        pc.sh = sh
        pc.state_path(PR).parent.mkdir(parents=True, exist_ok=True)
        pc.state_path(PR).write_text("{}")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.wt), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, path, text, message):
        (self.wt / path).write_text(text)
        self.git("add", path)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def remote(self):
        return self.git("ls-remote", "origin", "refs/heads/pr").split()[0]

    def end(self, status):
        report = self.root / "report"
        report.mkdir(exist_ok=True)
        (report / "fix-report.md").write_text(f"First finding: fixed.\nSecond finding: two rules disagree.\n{status}\n")
        return self.pc.fix(PR, 1, "stub", self.root / "verdict.md", self.head, None, done_in=report)

    def test_the_finished_commit_is_pushed_and_the_reason_is_kept(self):
        fixed = self.commit("app.py", "one = 3\n", "fix the first finding")
        new, note = self.end(BLOCKED)
        self.assertEqual((new, self.remote()), (fixed, fixed))
        self.assertIn(f"fixer said {BLOCKED}", note)
        self.assertEqual([row["head"] for row in self.rows if row["stage"] == "push"], [fixed])

    def test_nothing_is_pushed_without_a_commit_of_its_own(self):
        self.git("checkout", "-q", "main")
        self.commit("other.py", "two = 2\n", "main moved on")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertEqual(self.end(BLOCKED), (None, f"fixer said {BLOCKED}"))
        self.assertEqual(self.remote(), self.head)

    def test_a_project_rule_still_waits_for_a_person(self):
        self.commit("app.py", "one = 3\n", "fix the first finding")
        self.assertEqual(self.end("BLOCKED POLICY needs a history rewrite"),
                         (None, "fixer said BLOCKED POLICY needs a history rewrite"))
        self.assertEqual(self.remote(), self.head)

    def test_no_report_keeps_a_fixer_commit_off_the_remote(self):
        fixed = self.commit("app.py", "one = 3\n", "fix the first finding")
        report = self.root / "no-report"
        report.mkdir()
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "HEAD"), fixed)

        result = self.pc.fix(PR, 1, "stub", self.root / "verdict.md", self.head, None, done_in=report)

        self.assertEqual(result, (None, "fixer said NO-REPORT"))
        self.assertEqual(self.remote(), self.head)

    def test_uncommitted_changes_are_not_pushed(self):
        self.commit("app.py", "one = 3\n", "fix the first finding")
        (self.wt / "app.py").write_text("one = 4\n")
        self.assertEqual(self.end(BLOCKED), (None, f"fixer said {BLOCKED}"))
        self.assertEqual(self.remote(), self.head)

    def test_untracked_changes_are_not_pushed(self):
        self.commit("app.py", "one = 3\n", "fix the first finding")
        (self.wt / "unfinished.py").write_text("unfinished = True\n")
        self.assertEqual(self.end(BLOCKED), (None, f"fixer said {BLOCKED}"))
        self.assertEqual(self.remote(), self.head)

    def test_a_failed_check_pushes_nothing_and_is_named(self):
        self.commit("app.py", "one = 3\n", "fix the first finding")
        self.pc.ruff_added = lambda *_args: ["app.py:1 E702 multiple statements"]
        self.pc.autofix_ruff = lambda _wt, _head, new, *_rest: (new, ["app.py:1 E702 multiple statements"])
        new, note = self.end(BLOCKED)
        self.assertEqual((new, self.remote()), (None, self.head))
        self.assertTrue(note.startswith(f"fixer said {BLOCKED}"), note)
        self.assertIn("E702", note)

    def review_extra(self, head):
        """What the next reviewer is told at `head`, in a run that starts from the saved state."""
        told = []
        self.pc.review = lambda *_args, extra="", **_more: (told.append(extra), ("PASS", None, head))[1]
        self.pc.pr_info = lambda _pr: {"headRefName": "pr"}
        self.pc.branch_head = lambda _info: head
        ctx = SimpleNamespace(pc=self.pc, pr=PR, counts=defaultdict(int, rounds=2), class_note="", extra="",
                              a=SimpleNamespace(review_model="stub", no_post=True))
        chain_steps.agent_review(ctx, {"role": "review"})
        return told[0]

    def test_the_next_reviewer_gets_the_reason_in_a_later_run_too(self):
        fixed = self.commit("app.py", "one = 3\n", "fix the first finding")
        self.end(BLOCKED)
        self.assertIn("two rules disagree", self.review_extra(fixed))
        later = self.commit("app.py", "one = 5\n", "someone else's push")
        self.assertEqual(self.review_extra(later), "")

    def ui_review_extra(self, head):
        told = []
        self.pc.ui_review = lambda *_args, extra=None, **_more: (told.append(extra or ""), ("PASS", None, head))[1]
        self.pc.log = lambda *_args: None
        self.pc.ledger = lambda **_row: None
        ctx = SimpleNamespace(pc=self.pc, pr=PR, ui_tag="r1u1", head=head, st0={}, uvp=None, uhead=None,
                              a=SimpleNamespace(ui_model="stub"))
        chain_steps.agent_ui_review(ctx, {"role": "ui"})
        return told[0]

    def test_the_next_ui_reviewer_gets_the_reason_on_the_pushed_head(self):
        fixed = self.commit("app.py", "one = 3\n", "fix one UI finding")
        self.end(BLOCKED)
        self.assertIn("two rules disagree", self.ui_review_extra(fixed))

    def test_round_cap_does_not_claim_a_push_before_a_fixer_runs(self):
        import chain_engine

        ctx = SimpleNamespace(pc=SimpleNamespace(LIM={"max_steps": 2}), pr=PR, limits={},
                              counts=defaultdict(int), a=SimpleNamespace(max_rounds=0), shared=SimpleNamespace(owner=None))
        chain_steps.init(ctx)
        original_finish = chain_engine._finish
        chain_engine._finish = lambda current, _status, _end: current.why
        try:
            why = chain_engine._run_nodes(
                ctx, None, "round",
                {"round": {"count": "rounds", "limit": "max_rounds", "on_limit": "RESTING",
                            "why": "round cap: the last fix is pushed and not reviewed yet"}},
                {"RESTING": {}}, None,
            )
        finally:
            chain_engine._finish = original_finish
        self.assertNotIn("the last fix is pushed", why)


if __name__ == "__main__":
    unittest.main()
