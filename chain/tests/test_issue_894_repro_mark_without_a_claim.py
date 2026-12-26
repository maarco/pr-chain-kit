"""The loop marks a bug without steps while it still chooses, so before it holds a claim (#894).

Only the `gh` process is a stand-in here. The write goes through the real bin/pr-chain: a stand-in for `sh` hid that it
refuses every write without a claim."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = tempfile.TemporaryDirectory(prefix="repro-mark-")
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(Path(SCRATCH.name) / "work")
os.environ["XDG_STATE_HOME"] = str(Path(SCRATCH.name) / "state")  # the rate-limit guard's files
os.environ["GH_TOKEN"] = "stand-in"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("repro_mark_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
import shared_steps  # noqa: E402

MARK = "status/needs-repro"


class ReproMarkWithoutAClaim(unittest.TestCase):
    def setUp(self):
        self.labels, self.known, self.body, self.writes, self.reads, self.logs = {"ready", "bug"}, {MARK}, "", [], [], []
        pc.github.set_spawn(self.gh)
        self.addCleanup(pc.github.set_spawn, pc._spawn)
        self.assertIsNone(pc.current_shared_owner())
        client = SimpleNamespace(prs=lambda **kw: [], issues=self.issues, issue_dependency_counts=lambda **kw: {1: 0},
                                 get=self.read_body)
        program = SimpleNamespace(
            REPO=pc.REPO, BLOCK_LABELS=set(), CFG=SimpleNamespace(branch="main"), sh=pc.sh, github=pc.github,
            is_our_author=lambda _: True, exclusion=lambda *_: None, batch_pr_reason=lambda *_: None,
            state_path=lambda n: Path(SCRATCH.name) / str(n), excluded_issues=dict, build_history=dict,
            local_issue_work=lambda *args, **kw: None, local_issue_reconsiderable=lambda number: False,
            linked_issues=lambda pr: [], NO_BUILD=Path(SCRATCH.name) / "NO-BUILD", STOPFILE=Path(SCRATCH.name) / "STOP",
            gh_client=lambda: client, log=self.logs.append)
        nodes = {"shared_pick_issue": {"settings": {"eligible_labels": ["ready"], "blocked_labels": ["hold", MARK]}},
                 "shared_select": {"settings": {}}, "shared_scout": {"settings": {}}}
        authority = Mock()
        authority.read.return_value = authority.observe_staleness.return_value = None
        state = SimpleNamespace(enabled=True, workflow={"nodes": nodes}, authority=authority, selected=None, config={},
                                verification_delay=10, publisher_factory=None, owner=None, pr_number=None)
        self.ctx = SimpleNamespace(pc=program, shared=state, external_entry="auto", external_context={},
                                   node="shared_select", pr=None)

    def issues(self, **kw):
        return [{"number": 1, "title": "t", "state": "OPEN", "labels": sorted(self.labels), "assignees": [],
                 "updatedAt": "2026-01-01T00:00:00Z", "createdAt": "2026-01-01T00:00:00Z"}]

    def read_body(self, path, **kw):
        self.reads.append(path)
        return {"body": self.body}

    def gh(self, argv, **kw):
        args = argv[1:]
        done = lambda code=0, err="": subprocess.CompletedProcess(argv, code, "", err)  # noqa: E731
        if args[:2] == ["label", "create"]:
            self.known.add(args[2])
            return done()
        if args[:2] != ["issue", "edit"]:
            return done()
        label = args[-1]
        if label not in self.known:
            return done(1, f"failed to update: '{label}' not found")
        self.writes.append(args[-2:])
        (self.labels.add if args[-2] == "--add-label" else self.labels.discard)(label)
        return done()

    def passes(self, count):
        return [(shared_steps._choose(self.ctx) or {}).get("number") for _ in range(count)]

    def test_a_ready_bug_without_steps_gets_the_mark_once(self):
        self.assertEqual(self.passes(3), [None] * 3)
        self.assertEqual(self.writes, [["--add-label", MARK]])

    def test_the_mark_goes_away_and_the_bug_is_picked_when_the_text_is_complete(self):
        self.labels.add(MARK)
        self.body = "## Root cause\nThe cache key is stale."
        self.assertEqual(self.passes(1), [1])
        self.assertEqual(self.writes, [["--remove-label", MARK]])

    def test_a_repository_without_the_label_gets_it(self):
        self.known.clear()
        self.assertEqual(self.passes(2), [None] * 2)
        self.assertEqual(self.writes, [["--add-label", MARK]])
        self.assertFalse([line for line in self.logs if "could not" in line], self.logs)

    def test_a_mark_that_a_person_set_stays_and_costs_no_call(self):
        self.body = "## Steps to reproduce\n1. run it"
        for name, labels in (("not a bug", {"ready", MARK}), ("not ready to build", {"bug", MARK}),
                             ("held for another reason", {"ready", "bug", "hold", MARK})):
            with self.subTest(name):
                self.labels, self.writes, self.reads = set(labels), [], []
                self.assertEqual(self.passes(2), [None] * 2)
                self.assertEqual((self.writes, self.reads, self.labels), ([], [], labels))


if __name__ == "__main__":
    unittest.main()
