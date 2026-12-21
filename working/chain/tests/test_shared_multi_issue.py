"""Multi-issue PR links retain one PR owner across issue handoff and reporting."""
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_authority import (
    ClaimLifecycle,
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_steps import (
    _linked_issue_numbers,
    _read_candidate_claim,
    shared_handoff,
    shared_join_active_pr,
)
from shared_visibility import Visibility


class SharedMultiIssueTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="pr-chain-multi-issue-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

        def git(*args):
            subprocess.run(["git", *map(str, args)], check=True, capture_output=True)

        git("init", "--bare", self.root / "origin")
        self.authorities = []
        for name in ("first", "second"):
            clone = self.root / name
            git("clone", self.root / "origin", clone)
            self.authorities.append(
                SharedAuthority(GitPushRefStore(clone), verify_delay_seconds=0)
            )
        self.a, self.b = self.authorities
        self.repo = "sample/example"

    def resource(self, kind, number):
        return ResourceIdentity(self.repo, kind, number)

    def test_handoff_skips_live_secondary_then_joins_without_changing_pr_owner(self):
        primary = self.resource(ResourceKind.ISSUE, 31)
        secondary = self.resource(ResourceKind.ISSUE, 32)
        later = self.resource(ResourceKind.ISSUE, 33)
        pr = self.resource(ResourceKind.PR, 201)
        primary_owner = self.a.acquire(primary, "primary-worker", "primary-run")
        secondary_owner = self.b.acquire(secondary, "secondary-worker", "secondary-run")

        primary_ctx, primary_pc = self._issue_handoff_context(
            primary_owner, pr, None, self.a
        )
        primary_pc.handoff_pr = {
            "number": pr.number,
            "headRefName": "fix/issue-31",
            "closingIssuesReferences": [
                {"number": secondary.number, "repository": {"nameWithOwner": self.repo}},
                {"number": later.number, "repository": {"nameWithOwner": self.repo}},
            ],
        }
        self.assertEqual(shared_handoff(primary_ctx, {}), "pr_claim_established")
        handoff_result = primary_ctx.shared.selected["snapshot"]
        handoff = primary_ctx.shared.pr_snapshot
        self.assertIn(secondary, handoff_result.skipped_resources)
        self.assertEqual(primary_ctx.shared.handoff_skipped_resources, (secondary,))
        self.assertEqual(len(primary_pc.logs), 1)
        still_secondary = self.b.read(secondary)
        self.assertEqual(still_secondary.record.generation, secondary_owner.record.generation)
        self.assertEqual(still_secondary.record.run_id, secondary_owner.record.run_id)
        self.assertEqual(still_secondary.record.lifecycle, ClaimLifecycle.CLAIMED)
        self.assertNotIn(secondary, handoff.record.linked_resources)

        completed = self.a.complete_handoff(
            primary,
            primary_owner.record.generation,
            primary_owner.record.run_id,
            pr,
            handoff.record.generation,
            operation_id=handoff_result.operation_id,
        )
        pr_generation = completed.pull_request.record.generation
        pr_run_id = completed.pull_request.record.run_id
        linked_pr = self.b.read(pr)
        self.assertEqual(linked_pr.record.generation, pr_generation)
        self.assertEqual(linked_pr.record.run_id, "primary-run")
        self.assertIn(primary, linked_pr.record.linked_resources)
        self.assertIn(later, linked_pr.record.linked_resources)
        self.assertNotIn(secondary, linked_pr.record.linked_resources)
        self.assertEqual(self.b.read(later).record.lifecycle, ClaimLifecycle.RELEASED)

        # The secondary's existing builder reaches its own handoff. It links and
        # releases only its issue claim; it cannot acquire or replace the PR claim.
        ctx, pc = self._issue_handoff_context(
            secondary_owner, pr, linked_pr, self.b
        )
        self.assertEqual(shared_handoff(ctx, {}), "pr_joined_active")
        self.assertEqual(shared_join_active_pr(ctx, {}), "joined")
        self.assertIsNone(ctx.shared.owner)
        self.assertEqual(pc.shared_owner_writes, [None])
        self.assertEqual(pc.logs, [
            "issue #32 linked to active PR #201; the existing PR owner continues"
        ])

        final_pr = self.a.read(pr)
        final_secondary = self.a.read(secondary)
        self.assertEqual(final_pr.record.generation, pr_generation)
        self.assertEqual(final_pr.record.run_id, pr_run_id)
        self.assertEqual(final_pr.record.environment_id, "primary-worker")
        self.assertEqual(final_pr.record.lifecycle, ClaimLifecycle.WORKING)
        self.assertIn(secondary, final_pr.record.linked_resources)
        self.assertEqual(final_secondary.record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertEqual(final_secondary.record.handoff_status, "complete")
        self.assertIn(pr, final_secondary.record.linked_resources)
        self.assertTrue(self.b.verify(pr, pr_generation, pr_run_id))

        posts = []
        comments = defaultdict(list)

        def request(method, path, body=None, **kwargs):
            if path == "user":
                return {"login": "chain[bot]"}
            if method == "GET" and path.endswith("/comments"):
                return comments[path]
            if method == "POST" and path.endswith("/comments"):
                row = {
                    "id": len(posts) + 1,
                    "body": body["body"],
                    "user": {"login": "chain[bot]", "type": "Bot"},
                    "performed_via_github_app": {"slug": "chain"},
                }
                posts.append((path, body["body"]))
                comments[path].append(row)
                return row
            raise AssertionError((method, path, body))

        Visibility(
            self.a,
            final_pr,
            {"stage_labels": {}, "publisher_app_slug": "chain"},
            request=request,
        ).event("multi-issue-review", message="Review started")
        self.assertEqual(
            {path.rsplit("/", 2)[-2] for path, _body in posts},
            {"31", "32", "33", "201"},
        )

    def test_second_worker_cannot_adopt_active_pr_from_a_busy_secondary_issue(self):
        secondary = self.resource(ResourceKind.ISSUE, 42)
        pr = self.resource(ResourceKind.PR, 202)
        owner = self.b.acquire(secondary, "existing-issue-worker", "existing-issue-run")
        before = self.a.read(pr)
        if before is None:
            primary = self.resource(ResourceKind.ISSUE, 41)
            primary_owner = self.a.acquire(primary, "pr-owner", "pr-owner-run")
            handoff = self.a.begin_handoff(
                primary,
                primary_owner.record.generation,
                primary_owner.record.run_id,
                pr,
                branch="fix/issue-41",
                operation_id="handoff-primary-202",
            )
            before = self.a.complete_handoff(
                primary,
                primary_owner.record.generation,
                primary_owner.record.run_id,
                pr,
                handoff.pull_request.record.generation,
                operation_id=handoff.operation_id,
            ).pull_request

        pc = SimpleNamespace(REPO=self.repo)
        shared = SimpleNamespace(authority=self.a, selected={"kind": "issue", "number": 42})
        ctx = SimpleNamespace(pc=pc, shared=shared, external_context={})
        route, snapshot, _resource = _read_candidate_claim(ctx, "issue", secondary.number)
        self.assertEqual(route, "unavailable")
        self.assertEqual(snapshot.record.generation, owner.record.generation)
        current_pr = self.b.read(pr)
        self.assertEqual(current_pr.record.generation, before.record.generation)
        self.assertEqual(current_pr.record.run_id, before.record.run_id)
        self.assertTrue(self.b.verify(pr, before.record.generation, before.record.run_id))

    def test_failed_pr_reread_preserves_issue_and_pr_ownership(self):
        issue = self.resource(ResourceKind.ISSUE, 31)
        pr = self.resource(ResourceKind.PR, 201)
        owner = self.a.acquire(issue, "first", "issue-run")
        ctx, pc = self._issue_handoff_context(owner, pr, None, self.a)

        def changed_target(*_args):
            raise RuntimeError("PR target changed after selection")

        pc.read_shared_issue_pr = changed_target
        for already_claimed in (False, True):
            if already_claimed:
                self.b.acquire(pr, "second", "pr-run")
            before = self.a.read(pr)
            self.assertEqual(shared_handoff(ctx, {}), "error")
            self.assertIn("target changed", ctx.why)
            self.assertEqual(self.a.read(pr), before)
            self.assertEqual(self.a.read(issue), owner)

    def test_shared_links_reject_unknown_and_foreign_closing_issue_owners(self):
        ctx = SimpleNamespace(pc=SimpleNamespace(REPO=self.repo))
        row = {
            "closingIssuesReferences": [
                {"number": 51, "repository": {"nameWithOwner": self.repo}},
                {"number": 52, "repository": {"nameWithOwner": "elsewhere/project"}},
                {"number": 53},
            ],
            "body": "Fixes #54 and closes elsewhere/project#55",
        }
        self.assertEqual(
            _linked_issue_numbers(ctx, row, require_repository=True), {51, 54}
        )

    def test_shared_links_ignore_issue_references_with_too_many_digits(self):
        ctx = SimpleNamespace(pc=SimpleNamespace(REPO=self.repo))
        row = {
            "closingIssuesReferences": [],
            "body": "Fixes #54 and Fixes #" + "9" * 5000,
        }

        self.assertEqual(_linked_issue_numbers(ctx, row, require_repository=True), {54})

    def _issue_handoff_context(self, issue_snapshot, pr, pr_snapshot, authority):
        owner = SimpleNamespace(
            authority=authority,
            snapshot=issue_snapshot,
            resource=issue_snapshot.record.resource,
            kind="issue",
            number=issue_snapshot.record.resource.number,
            generation=issue_snapshot.record.generation,
            run_id=issue_snapshot.record.run_id,
            publisher=None,
            supervisor=None,
            stopped=False,
        )

        class PC:
            REPO = issue_snapshot.record.resource.repository
            DRY = False
            STOPFILE = SimpleNamespace(exists=lambda: False)

            def __init__(self):
                self.logs = []
                self.shared_owner_writes = []
                self.handoff_pr = {"number": pr.number, "headRefName": "fix/issue-31"}

            def read_shared_issue_pr(self, issue, number):
                assert (issue, number) == (issue_snapshot.record.resource.number, pr.number)
                return self.handoff_pr

            def log(self, message):
                self.logs.append(message)

            def set_shared_owner(self, value):
                self.shared_owner_writes.append(value)

        pc = PC()
        shared = SimpleNamespace(
            authority=authority,
            owner=owner,
            issue_owner=owner,
            verified=True,
            selected={
                "kind": "pr",
                "number": pr.number,
                "handoff": True,
                "branch": "fix/issue-31",
            },
            candidate_pr={"number": pr.number, "links": [31, 32, 33]},
            pr_number=pr.number,
            pr_snapshot=pr_snapshot,
            handoff=False,
            active_pr_join=None,
        )
        ctx = SimpleNamespace(
            pc=pc,
            shared=shared,
            external_context={},
            why=None,
            node="shared_handoff",
        )
        return ctx, pc


if __name__ == "__main__":
    unittest.main()
