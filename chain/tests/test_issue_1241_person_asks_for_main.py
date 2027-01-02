"""#1241: a fixer that answers a person's comment starts with main merged in, so its brief never forbids a merge the person
asked for. Real git repositories, the real comment writer and the real fix(); no agent and no GitHub."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
PR = 1241
FORBIDS = "Do not merge it."


class PersonAsksForMain(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue1241-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(self.root / "work"))
        loader = importlib.machinery.SourceFileLoader("pc1241", str(ROOT / "bin/pr-chain"))
        pc = self.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        # the config is read once per process, so KIT_WORK alone gives every test the first test's folder
        pc.WORK, pc.LEDGER = self.root / "work", self.root / "work" / "ledger.jsonl"
        self.repo = pc.CHECKOUT = self.root / "checkout"
        subprocess.run(["git", "init", "-q", "--bare", str(self.root / "origin.git")], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.git("remote", "add", "origin", str(self.root / "origin.git"))
        self.commit("app.py", "one = 1\n", "base")
        self.git("checkout", "-qb", "pr")
        self.head = self.commit("feature.py", "two = 2\n", "the pull request")
        self.git("checkout", "-q", "main")
        self.main = self.commit("other.py", "three = 3\n", "main moved on")
        self.git("push", "-q", "origin", "main", "pr")
        self.git("fetch", "-q", "origin")
        pc.wt_for = lambda _directory: self.root / "fixer-worktree"
        pc.install_hook = lambda *_: None
        pc.CFG.land_mode = "batch"  # a clean, recent branch stays without main in this mode
        info = {"number": PR, "state": "OPEN", "isCrossRepository": False, "headRefName": "pr", "headRefOid": self.head}
        pc.pr_info = lambda _pr: info
        pc.branch_head = lambda _info: self.head
        pc.public_pr_body = pc.issues_text = pc.ci_evidence = lambda *_: ""
        pc.pr_body_guidance = lambda *_: ""
        pc.state_path(PR).parent.mkdir(parents=True, exist_ok=True)
        pc.state_path(PR).write_text("{}")

    def git(self, *args, at=None):
        return subprocess.run(["git", "-C", str(at or self.repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, path, text, message):
        (self.repo / path).write_text(text)
        self.git("add", path)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def comment(self):
        return self.pc.prepare_shared_human_seed(PR, {"gate_head": self.head}, [("2026-01-01T00:00:00Z", "Merge main and rerun.")])

    def fix(self, verdict, agent=None):
        """Run fix(). Returns (what it returned, the brief, whether main was in the fixer's worktree at the start)."""
        seen = {}

        def run_agent(_role, _model, brief, wt, d, _pr, **_options):
            seen["brief"] = brief.read_text()
            seen["main"] = self.main in self.git("rev-list", "HEAD", at=wt).split()
            (d / "fix-report.md").write_text((agent(wt) if agent else "DISPUTE") + "\n")
            return {}

        self.pc.run_agent = run_agent
        return self.pc.fix(PR, 1, "stub", verdict, self.head, None), seen["brief"], seen["main"]

    def test_a_persons_comment_takes_main_in(self):
        _, brief, has_main = self.fix(self.comment())
        self.assertIn("Merge main and rerun.", brief)
        self.assertNotIn(FORBIDS, brief)
        self.assertTrue(has_main)

    def test_a_reviewers_finding_leaves_the_branch_as_reviewed(self):
        verdict = self.root / "verdict.md"
        verdict.write_text(f"FAIL\nhead {self.head}\nFindings:\n- P1 app.py:1 - wrong\n")
        _, brief, has_main = self.fix(verdict)
        self.assertIn(FORBIDS, brief)
        self.assertFalse(has_main)

    def test_a_dispute_of_the_comment_still_counts(self):
        """The merge the script made itself is not a change by the fixer."""
        self.assertEqual(self.fix(self.comment())[0], ("DISPUTE", "DISPUTE\n"))

    def test_a_dispute_with_a_commit_of_the_fixer_is_refused(self):
        def commits(wt):
            (wt / "feature.py").write_text("two = 3\n")
            self.git("commit", "-qam", "a change", at=wt)
            return "DISPUTE"

        self.assertEqual(self.fix(self.comment(), commits)[0], (None, "fixer disputed human feedback but the head changed"))


if __name__ == "__main__":
    unittest.main()
