"""The loop marks a bug without steps while it still chooses, so before it holds a claim (#894).

Only the `gh` process is a stand-in here. The write goes through the real bin/pr-chain: a stand-in for `sh` hid that it
refuses every write without a claim."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
shared_steps = importlib.import_module("shared_steps")

MARK = "status/needs-repro"


class ReproMarkWithoutAClaim(unittest.TestCase):
    def setUp(self):
        self.labels, self.known, self.body, self.writes, self.reads, self.logs = {"ready", "bug"}, {MARK}, "", [], [], []
        self.state_lock = threading.Lock()
        self.missing_edit_barrier = self.create_label_barrier = None
        self.label_create_attempts = 0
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

        def done(code=0, err=""):
            return subprocess.CompletedProcess(argv, code, "", err)

        if args[:2] == ["label", "create"]:
            if self.create_label_barrier:
                self.create_label_barrier.wait(timeout=5)
            with self.state_lock:
                self.label_create_attempts += 1
                if args[2] in self.known:
                    return done(1, f"label '{args[2]}' already exists")
                self.known.add(args[2])
            return done()
        if args[:2] != ["issue", "edit"]:
            return done()
        label = args[-1]
        with self.state_lock:
            known = label in self.known
        if not known:
            if self.missing_edit_barrier:
                self.missing_edit_barrier.wait(timeout=5)
            return done(1, f"failed to update: '{label}' not found")
        with self.state_lock:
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

    def test_a_blocked_bug_keeps_its_mark_without_reading_the_body(self):
        self.labels.add(MARK)
        self.body = "## Root cause\nThe cache key is stale."
        self.ctx.pc.gh_client().issue_dependency_counts = lambda **kwargs: {1: 1}
        self.assertEqual(self.passes(1), [None])
        self.assertEqual((self.reads, self.writes, self.labels), ([], [], {"ready", "bug", MARK}))

    def test_pick_preview_does_not_add_the_missing_reproduction_label(self):
        self.ctx.external_context = {"preview": True}

        self.assertFalse(shared_steps._has_repro(self.ctx, {"number": 1, "labels": ["ready", "bug"]}))
        self.assertEqual((self.writes, self.labels), ([], {"ready", "bug"}))

    def test_a_repository_without_the_label_gets_it(self):
        self.known.clear()
        self.assertEqual(self.passes(2), [None] * 2)
        self.assertEqual(self.writes, [["--add-label", MARK]])
        self.assertFalse([line for line in self.logs if "could not" in line], self.logs)

    def test_concurrent_add_and_missing_label_creation_are_idempotent(self):
        self.known.clear()
        self.missing_edit_barrier = threading.Barrier(2)
        self.create_label_barrier = threading.Barrier(2)
        contexts = []
        for _ in range(2):
            ctx = SimpleNamespace(**vars(self.ctx))
            ctx.shared = SimpleNamespace(**vars(self.ctx.shared))
            contexts.append(ctx)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(shared_steps._choose, contexts))

        self.assertEqual(results, [None, None])
        self.assertEqual(self.label_create_attempts, 2)
        self.assertEqual(self.known, {MARK})
        self.assertEqual(self.writes, [["--add-label", MARK], ["--add-label", MARK]])
        self.assertEqual(self.labels, {"ready", "bug", MARK})
        self.assertFalse([line for line in self.logs if "could not" in line], self.logs)

    def test_a_mark_that_a_person_set_stays_and_costs_no_call(self):
        self.body = "## Steps to reproduce\n1. run it"
        for name, labels in (("not a bug", {"ready", MARK}), ("not ready to build", {"bug", MARK}),
                             ("held for another reason", {"ready", "bug", "hold", MARK})):
            with self.subTest(name):
                self.labels, self.writes, self.reads = set(labels), [], []
                self.assertEqual(self.passes(2), [None] * 2)
                self.assertEqual((self.writes, self.reads, self.labels), ([], [], labels))

    def test_unavailable_claim_does_not_read_or_clear_a_complete_mark(self):
        self.labels.add(MARK)
        self.body = "## Root cause\nThe cache key is stale."
        with patch.object(shared_steps, "_read_candidate_claim", return_value=("unavailable", None, "issue:1")):
            self.assertEqual(self.passes(1), [None])
        self.assertEqual((self.reads, self.writes, self.labels), ([], [], {"ready", "bug", MARK}))

    def test_unavailable_claim_does_not_mark_an_incomplete_bug(self):
        self.body = "No reproduction steps or named cause."
        with patch.object(shared_steps, "_read_candidate_claim", return_value=("unavailable", None, "issue:1")):
            self.assertEqual(self.passes(1), [None])
        self.assertEqual((self.reads, self.writes, self.labels), ([], [], {"ready", "bug"}))

    def test_pick_fallback_checks_claim_before_reading_or_changing_the_mark(self):
        self.labels.add(MARK)
        self.body = "## Root cause\nThe cache key is stale."
        self.ctx.shared.candidate_pr = None
        with patch.object(shared_steps, "_read_candidate_claim", return_value=("unavailable", None, "issue:1")):
            shared_steps.shared_pick_issue(self.ctx, {})
        self.assertEqual((self.reads, self.writes, self.labels), ([], [], {"ready", "bug", MARK}))


if __name__ == "__main__":
    unittest.main()
