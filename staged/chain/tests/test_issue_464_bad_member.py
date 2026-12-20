"""#464 bad member: one batch member that fails validation is left out alone; the valid members still plan, land and resume.
Each failing case puts one broken member next to a valid member and expects the valid one to go on. The control cases
pass on every head and show the harness reaches the batch code."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue464_bad_member", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_authority = importlib.import_module("shared_authority")


def claim(number, lifecycle=shared_authority.ClaimLifecycle.WAITING, wake="status:BATCH-READY", pending=None):
    record = types.SimpleNamespace(lifecycle=lifecycle, wake_condition=wake, pending_effect=pending,
                                   owned_branch_ref=f"refs/heads/branch-{number}", generation=1, run_id="run-1")
    return types.SimpleNamespace(record=record)


def view(number, **changes):
    """What _shared_batch_latest_info returns for an open, approved, same-repository PR of ours."""
    info = {"number": number, "state": "OPEN", "isDraft": False, "headRefOid": f"h{number}",
            "headRefName": f"branch-{number}", "baseRefName": pc.CFG.branch,
            "author": {"login": "maarco"}, "labels": [], "reviewDecision": "APPROVED"}
    info.update(changes)
    return info


class FakeAuthority:
    def __init__(self, claims):
        self.claims = claims  # number -> snapshot, or None when the PR has no claim

    def read(self, resource):
        return self.claims.get(resource.number)

    def observe_staleness(self, resource):
        return None  # no observation yet: an active owner is not stale


class BadMember(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.logged = []

    def tearDown(self):
        self.tmp.cleanup()

    def write_ready(self, numbers=(1, 2)):
        for n in numbers:
            path = self.work / "prs" / str(n) / "STATE.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"status": "BATCH-READY", "gate_head": f"h{n}"}))

    def members(self, claims, latest, *, local=(1, 2), batch=("1", "2"), manifest_missing=()):
        """Numbers of the members _shared_batch_open_members admits for one pass."""
        self.write_ready(local)
        rows = [{"number": n, "baseRefName": pc.CFG.branch} for n in (1, 2)]
        client = types.SimpleNamespace(prs=lambda **_kw: rows)

        def manifest(_authority, resource, _snapshot):
            return None if resource.number in manifest_missing else {"saved_state": {"gate_head": f"h{resource.number}"}}

        with patch.object(pc, "WORK", self.work), patch.object(pc, "log", self.logged.append), \
                patch.object(pc, "gh_client", lambda: client), \
                patch.object(pc, "_shared_batch_latest_info", side_effect=latest), \
                patch.object(pc, "_shared_batch_manifest", side_effect=manifest), \
                patch.object(pc, "is_our_author", lambda login: login == "maarco"):
            batch_state = {"pr": None, "heads": {n: f"h{n}" for n in batch}}
            return [m[0] for m in pc._shared_batch_open_members(FakeAuthority(claims), batch_state)]

    def test_control_all_members_valid_are_all_admitted(self):
        self.assertEqual(self.members({1: claim(1), 2: claim(2)}, lambda n: view(n)), [1, 2])

    def test_missing_claim_for_one_member_leaves_only_that_member_out(self):
        self.assertEqual(self.members({1: None, 2: claim(2)}, lambda n: view(n)), [2])
        self.assertNotEqual(json.loads((self.work / "prs/1/STATE.json").read_text()).get("status"), "BATCH-READY")

    def test_author_outside_the_chain_leaves_only_that_member_out(self):
        def latest(n):
            if n == 1:
                return view(n, author={"login": "stranger"})
            return view(n)

        self.assertEqual(self.members({1: claim(1), 2: claim(2)}, latest), [2])

    def test_failed_gh_read_for_one_member_leaves_only_that_member_out(self):
        def latest(n):
            if n == 1:
                raise RuntimeError("gh pr view 1: HTTP 502")
            return view(n)
        self.assertEqual(self.members({1: claim(1), 2: claim(2)}, latest), [2])

    def test_malformed_gh_answer_for_one_member_leaves_only_that_member_out(self):
        def latest(n):
            return None if n == 1 else view(n)

        self.assertEqual(self.members({1: claim(1), 2: claim(2)}, latest), [2])

    def test_no_checkpoint_gate_for_one_member_leaves_only_that_member_out(self):
        self.assertEqual(self.members({1: claim(1), 2: claim(2)}, lambda n: view(n), manifest_missing=(1,)), [2])

    def test_unresolved_publication_for_one_member_leaves_only_that_member_out(self):
        claims = {1: claim(1, pending={"op": "publish"}), 2: claim(2)}
        with patch("shared_publisher.reconcile_pending_publication", return_value=False), \
                patch.object(pc.config, "SHARED_CONFIG", {"github": {}}):
            self.assertEqual(self.members(claims, lambda n: view(n)), [2])

    def test_unconfirmed_publication_on_a_pr_outside_the_batch_does_not_stop_the_pass(self):
        claims = {1: claim(1), 2: claim(2, pending={"op": "publish"})}
        with patch("shared_publisher.reconcile_pending_publication", return_value=False), \
                patch.object(pc.config, "SHARED_CONFIG", {"github": {}}):
            self.assertEqual(self.members(claims, lambda n: view(n), local=(1,), batch=("1",)), [1])

    def open_batch_lap(self, member_rollup):
        """One batch_open_step over an open batch of #1 and #2 whose batch checks are green. member_rollup(n) answers
        a member's own statusCheckRollup read, or raises."""
        main = "m"
        b = {"pr": 900, "url": "u", "branch": "merge-flow/batch-1", "base": main, "commit": "c",
             "heads": {"1": "h1", "2": "h2"}, "opened": "2026-12-17T00:00:00Z", "queue": [], "held": []}
        closes = []

        def gh_json(*args):
            if args[-1] == "statusCheckRollup":
                return {"statusCheckRollup": member_rollup(int(args[2]))}
            return {"state": "OPEN", "isDraft": False, "headRefOid": "c", "baseRefName": pc.CFG.branch,
                    "statusCheckRollup": []}

        def end(b_, comment, _rows, red=None):
            closes.append(comment)
            return dict(b_, pr=None)

        green, red = next(iter(pc.BATCH_PASS)), next(iter(pc.BATCH_RED))

        def check(rollup):
            return {c: (red if rollup == ["bad"] else green) for c in pc.kit.CHECKS}

        chains = []
        with patch.object(pc, "WORK", self.work), patch.object(pc, "log", self.logged.append), \
                patch.object(pc, "DRY", False), patch.object(pc, "gh_json", side_effect=gh_json), \
                patch.object(pc.kit, "check_results", check), \
                patch.object(pc, "sh", lambda *_a, **_kw: types.SimpleNamespace(returncode=0, stdout=main + "\n", stderr="")), \
                patch.object(pc.merge_flow, "verify", return_value=[]), \
                patch.object(pc, "batch_end", side_effect=end):
            _after, plan_now = pc.batch_open_step(
                b, {1: "h1", 2: "h2"}, {1: {"gate_head": "h1"}, 2: {"gate_head": "h2"}}, [], chains, set(), set())
        return closes, plan_now, chains

    def test_control_a_red_member_closes_the_batch_and_its_chain_reruns(self):
        closes, plan_now, chains = self.open_batch_lap(lambda n: ["bad"] if n == 1 else [])
        self.assertEqual((len(closes), "#1" in closes[0], plan_now, chains), (1, True, True, [(1, None)]))

    def test_unreadable_member_after_the_batch_merged_does_not_stop_the_others(self):
        self.write_ready()
        b = {"pr": 900, "branch": "merge-flow/batch-1", "base": "m", "commit": "c", "heads": {"1": "h1", "2": "h2"}}

        def pr_info(number, **_kw):
            if number == 1:
                raise RuntimeError("gh pr view 1: HTTP 502")
            return view(2, state="MERGED")

        ended = []
        with patch.object(pc, "WORK", self.work), patch.object(pc, "log", self.logged.append), \
                patch.object(pc, "DRY", False), patch.object(pc, "pr_info", side_effect=pr_info), \
                patch.object(pc, "sh", lambda *_a, **_kw: types.SimpleNamespace(returncode=0, stdout="", stderr="")), \
                patch.object(pc, "ledger", lambda **_kw: None), \
                patch.object(pc, "_shared_batch_delete_branch", lambda *_a: True), \
                patch.object(pc, "batch_clear", lambda _b: None), \
                patch.object(pc, "die", side_effect=lambda n, status, _why: ended.append((n, status)) or status):
            pc.batch_landed(b, [])
        self.assertEqual(ended, [(2, "MERGED")])

    def test_a_malformed_state_file_for_one_pr_leaves_only_that_pr_out(self):
        self.write_ready((2,))
        bad = self.work / "prs" / "1" / "STATE.json"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("{not json")
        with patch.object(pc, "WORK", self.work):
            self.assertEqual(sorted(pc.batch_ready()), [2])


if __name__ == "__main__":
    unittest.main()
