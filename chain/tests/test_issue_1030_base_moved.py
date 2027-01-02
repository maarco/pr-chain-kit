"""A merge during the pre-build review of an issue does not throw a "build it" away; only a close rests on main (#1030)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("base_moved", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

REVIEWED, MOVED = "a" * 40, "b" * 40
OPEN, BEFORE, AFTER = "OPEN", "2026-01-01T00:00:00Z", "2026-01-01T00:05:00Z"


class BaseMoved(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.main, self.state, self.updated, self.writes = REVIEWED, OPEN, BEFORE, []

    def github(self, *args):
        if args[:2] == ("issue", "view"):
            if args[2] == "34":
                return {"number": 34, "id": "I_34", "state": self.state, "updatedAt": self.updated}
            return {"number": int(args[2]), "state": OPEN, "updatedAt": BEFORE}
        if args[:2] == ("pr", "view"):
            return {"number": int(args[2]), "state": OPEN,
                    "closingIssuesReferences": [{"number": 34, "id": "I_34"}]}
        return [[]]

    def command(self, *args, **_more):
        if args[0] == "gh":
            self.writes.append(args[2])
        return subprocess.CompletedProcess(args, 0, f"{self.main}\trefs/heads/main\n", "")

    def review(self, outcome, during=lambda: None, **more):
        """The route of one review; `during` is what happens on GitHub while the reviewer reads."""
        decision = {"outcome": outcome, "explanation": "Read it.", "evidence": [{"reference": "x.py", "finding": "Seen."}],
                    "unverified": [], "related_issue": None, "related_pr": None, "comment": "Text.", **more}

        def agent(_role, _model, _brief, _cwd, out, _issue):
            (out / "decision.json").write_text(json.dumps(decision))
            during()
            return {"rc": 0}

        with patch.multiple(
            pc, gh_json=self.github, sh=self.command, run_agent=agent, CHECKOUT=self.root, WORK=self.root,
            WT_ROOT=self.root / "wt", STOPFILE=self.root / "STOP", NO_BUILD=self.root / "NO-BUILD",
            make_wt=lambda path, *_args, **_kwargs: path.mkdir(parents=True),
            drop_wt=lambda path, *_args, **_kwargs: shutil.rmtree(path, ignore_errors=True),
        ), patch.object(pc.config, "prompt_file", return_value=ROOT / "chain/prompts/issue-preflight.md"):
            try:
                return pc.preflight_issue(34, SimpleNamespace(review_model="fixture"), self.root, REVIEWED)
            except ValueError as exc:
                return f"error: {exc}"

    def merge(self):
        self.main = MOVED

    def test_a_merge_during_the_review_does_not_stop_a_build(self):
        self.assertEqual(self.review("BUILD", self.merge), "build")
        self.assertEqual(self.writes, [])

    def test_a_merge_during_the_review_does_not_stop_the_wait_for_an_open_pull_request(self):
        self.assertEqual(self.review("COVERED_BY_OPEN_PR", self.merge, related_pr=25), {"wait_pr": 25})
        self.assertEqual(self.writes, [])

    def test_a_merge_during_the_review_stops_a_close(self):
        for outcome, more in (("CLOSE_FIXED", {}), ("CLOSE_DUPLICATE", {"related_issue": 12})):
            with self.subTest(outcome):
                self.main = REVIEWED
                self.assertEqual(self.review(outcome, self.merge, **more), "error: base branch changed during pre-build review")
                self.assertEqual(self.writes, [])

    def test_a_close_on_the_reviewed_main_goes_through(self):
        self.assertEqual(self.review("CLOSE_FIXED"), "closed")
        self.assertEqual(self.writes, ["comment", "close"])

    def test_a_changed_or_closed_issue_still_wins_over_a_build(self):
        def edited():
            self.merge()
            self.updated = AFTER

        def closed():
            self.merge()
            self.state = "CLOSED"

        self.assertEqual(self.review("BUILD", edited), "retry")
        self.updated = BEFORE
        self.assertEqual(self.review("BUILD", closed), "closed")
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
