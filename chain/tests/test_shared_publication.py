"""Run the publisher, batch writer and environment registry against independent Git clients."""
import contextlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_publisher
from shared_authority import (
    GitPushRefStore,
    LostOwnership,
    PendingEffect,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_batch import BatchPublisher
from shared_environments import register
from shared_publisher import Publisher
from shared_visibility import Visibility, reconcile_pending


class SharedPublicationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.slug = "sample/example"
        def git(*args):
            subprocess.run(["git", *map(str, args)], check=True, capture_output=True)
        git("init", "--bare", self.root / "origin")
        self.hosts = []
        for name in ("first", "second"):
            path = self.root / name
            git("clone", self.root / "origin", path)
            self.hosts.append(SharedAuthority(GitPushRefStore(path), verify_delay_seconds=0))

    def claim(self, number, kind=ResourceKind.PR):
        return self.hosts[0].acquire(ResourceIdentity(self.slug, kind, number), "machine-a", "run-a")

    def test_missing_ack_for_comment_is_recovered_from_remote_without_reposting(self):
        snap = self.claim(34, ResourceKind.ISSUE)
        sent = []
        login = "controller"
        config = {"stage_labels": {"review": "chain/review"}}
        def request(method, path, body=None, **kwargs):
            if method == "POST":
                sent.append({"id": 101, "user": {"login": "controller"}, "body": body["body"]})
                return sent[-1]
            if path == "user":
                return {"login": login}
            self.assertEqual(method, "GET")
            return sent
        authority = self.hosts[0]
        visibility = Visibility(authority, snap, config, request=request)
        from unittest.mock import patch
        with patch.object(authority, "finish_effect", side_effect=ConnectionError), self.assertRaises(ConnectionError):
            visibility.event("started", message="Build started")
        other = self.hosts[1]
        login = "replacement"
        pending = other.read(snap.record.resource)
        self.assertEqual(pending.record.pending_effect["details"]["login"], "controller")
        # A matching marker posted by the new account cannot stand in for the
        # original request whose network response was lost.
        sent[0]["user"]["login"] = "replacement"
        self.assertFalse(reconcile_pending(other, pending, config, request=request))
        sent[0]["user"]["login"] = "controller"
        self.assertTrue(reconcile_pending(other, other.read(snap.record.resource), config, request=request))
        Visibility(other, snap, config, request=request).event("started", message="Build started")
        self.assertEqual(len(sent), 1)

    def test_pre_node_visibility_waits_for_inflight_checkpoint_comment(self):
        snap = self.claim(48, ResourceKind.ISSUE)
        authority = self.hosts[0]
        post_started, finish_post = threading.Event(), threading.Event()
        comments, failures = [], []

        def request(method, path, body=None, **kwargs):
            if path == "user":
                return {"login": "controller"}
            if path.endswith("/comments") and method == "POST":
                post_started.set()
                if not finish_post.wait(60):
                    raise TimeoutError("test did not release the checkpoint comment POST")
                comment = {"id": 101, "user": {"login": "controller"}, "body": body["body"]}
                comments.append(comment)
                return comment
            if path.endswith("/comments") and method == "GET":
                return list(comments)
            raise AssertionError((method, path))

        config = {"stage_labels": {}}

        def publish_checkpoint():
            try:
                Visibility(authority, snap, config, request=request).event(
                    "checkpoint", message="Checkpoint saved"
                )
            except Exception as exc:  # noqa: BLE001 - relay thread exceptions to the test runner
                failures.append(exc)

        publisher = threading.Thread(target=publish_checkpoint)
        publisher.start()
        self.assertTrue(post_started.wait(60), "checkpoint comment POST did not start")
        release = threading.Timer(0.5, finish_post.set)
        release.start()
        try:
            Visibility(authority, snap, config, request=request).event("before-node")
        finally:
            finish_post.set()
            publisher.join(60)
            release.join(60)
        self.assertFalse(publisher.is_alive(), "checkpoint comment publisher did not finish")
        self.assertEqual(failures, [])

    def test_pre_node_visibility_waits_for_inflight_batch_publication(self):
        members = [self.claim(71), self.claim(72)]
        authority = self.hosts[0]
        batch = BatchPublisher(authority, members)
        post_started, finish_post = threading.Event(), threading.Event()
        failures = []
        details = {"action": "ready", "repository": self.slug, "pr": 72,
                   "head": "a" * 40, "actor": "controller", "base": "main"}

        def send():
            post_started.set()
            if not finish_post.wait(60):
                raise TimeoutError("test did not release the batch provider send")
            return {"returncode": 0}

        def publish_batch():
            try:
                batch.perform(
                    "batch-ready", "github-land", details, send, lambda _details: object()
                )
            except Exception as exc:  # noqa: BLE001 - relay thread exceptions to the test runner
                failures.append(exc)

        publisher = threading.Thread(target=publish_batch)
        publisher.start()
        self.assertTrue(post_started.wait(60), "batch provider send did not start")
        from unittest.mock import patch

        release = threading.Timer(0.5, finish_post.set)
        release.start()
        try:
            with patch("shared_landing.observe", return_value=object()):
                Visibility(authority, members[1], {"stage_labels": {}}).event("before-node")
        finally:
            finish_post.set()
            publisher.join(60)
            release.join(60)
        self.assertFalse(publisher.is_alive(), "batch publisher did not finish")
        self.assertEqual(failures, [])

    def test_batch_visibility_reconciliation_acquires_members_in_batch_order(self):
        from contextlib import contextmanager
        from unittest.mock import patch

        from shared_publisher import Confirmed
        from shared_publisher import PendingEffect as PublisherPendingEffect

        members = [self.claim(73), self.claim(74)]
        authority = self.hosts[0]
        batch = BatchPublisher(authority, members)
        details = {"action": "ready", "repository": self.slug, "pr": 74,
                   "head": "b" * 40, "actor": "controller", "base": "main"}

        def fail_send():
            raise ConnectionError("test leaves the batch effect pending")

        with self.assertRaises(PublisherPendingEffect):
            batch.perform(
                "batch-ready", "github-land", details, fail_send, lambda _details: object()
            )

        active_locks = []
        acquired = []
        serialize_resources = authority.serialize_resources
        serialize_resource = authority._serialize_resource

        @contextmanager
        def record_resources(resources):
            locked = frozenset(resources)
            active_locks.append(locked)
            try:
                with serialize_resources(locked):
                    yield
            finally:
                active_locks.pop()

        @contextmanager
        def record_resource(resource):
            acquired.append(resource.ref)
            with serialize_resource(resource):
                yield

        expected = frozenset(member.record.resource for member in members)
        expected_order = sorted(resource.ref for resource in expected)

        def observe(_details):
            self.assertTrue(active_locks, "provider observation ran without a batch lock")
            self.assertEqual(active_locks[-1], expected)
            self.assertEqual(acquired, expected_order)
            return Confirmed({"returncode": 0})

        with (
            patch.object(authority, "serialize_resources", new=record_resources),
            patch.object(authority, "_serialize_resource", new=record_resource),
            patch("shared_landing.observe", side_effect=observe),
        ):
            Visibility(authority, members[1], {"stage_labels": {}}).event("before-node")

    def test_visible_labels_preserve_human_blockers_and_reconcile_lost_ack(self):
        snap = self.claim(34)
        labels = {"human-added", "chain/needs-person"}
        config = {"stage_labels": {"review": "chain/review", "audit": "chain/audit",
                                   "needs_person": "chain/needs-person"}}
        def request(method, path, body=None, **kwargs):
            if path.startswith(f"repos/{self.slug}/labels/"):
                from urllib.parse import unquote
                return {"name": unquote(path.rsplit("/", 1)[1])}
            if method == "POST":
                labels.update(body["labels"])
                if not lost:
                    lost.append(path)
                    raise ConnectionError("the change was made, but its answer was lost")
            elif method == "DELETE":
                from urllib.parse import unquote
                labels.remove(unquote(path.split("/")[-1]))
            return [{"name": value} for value in labels]
        lost = []
        Visibility(self.hosts[0], snap, config, request=request).event("reviewing", stage="review")
        self.assertIn("chain/review", labels)
        other = self.hosts[1]
        Visibility(other, snap, config, request=request).event("auditing", stage="audit")
        self.assertEqual(labels, {"human-added", "chain/needs-person", "chain/audit"})
        self.assertIsNone(other.read(snap.record.resource).record.pending_effect)

    def test_resumed_pr_clears_needs_person_from_linked_issue_only(self):
        issue = self.claim(34, ResourceKind.ISSUE)
        pull_request = self.claim(201, ResourceKind.PR)
        handoff = self.hosts[0].link_issue_to_active_pr(
            issue.record.resource,
            issue.record.generation,
            issue.record.run_id,
            pull_request.record.resource,
            pr_generation=pull_request.record.generation,
            pr_run_id=pull_request.record.run_id,
            pr_expected_oid=pull_request.oid,
            operation_id="handoff-201",
        )
        labels = {
            34: {"chain/needs-person", "chain/audit"},
            201: {"chain/needs-person", "chain/audit"},
        }
        config = {"stage_labels": {"review": "chain/review", "audit": "chain/audit",
                                   "needs_person": "chain/needs-person"}}

        def request(method, path, body=None, **kwargs):
            if method == "GET" and "/issues/" in path and path.endswith("/labels"):
                number = int(path.split("/issues/")[1].split("/")[0])
                return [{"name": name} for name in labels[number]]
            if method == "GET" and "/labels/" in path:
                from urllib.parse import unquote
                return {"name": unquote(path.rsplit("/", 1)[1])}
            if method == "POST" and path.endswith("/labels"):
                number = int(path.split("/issues/")[1].split("/")[0])
                labels[number].update(body["labels"])
                return [{"name": name} for name in labels[number]]
            if method == "DELETE" and "/issues/" in path:
                from urllib.parse import unquote
                number = int(path.split("/issues/")[1].split("/")[0])
                labels[number].discard(unquote(path.rsplit("/", 1)[1]))
                return [{"name": name} for name in labels[number]]
            raise AssertionError((method, path))

        visibility = Visibility(self.hosts[0], handoff.pull_request, config, request=request)
        visibility.event("waiting", stage="needs_person")
        self.assertIn("chain/needs-person", labels[201])
        labels[201].remove("chain/needs-person")
        visibility.event("resumed", stage="review")

        self.assertNotIn("chain/needs-person", labels[201])
        self.assertNotIn("chain/needs-person", labels[34])
        self.assertIn("chain/review", labels[201])
        self.assertIn("chain/review", labels[34])

    def test_stage_label_is_provisioned_and_recovers_lost_create_reply(self):
        from urllib.parse import unquote

        import github
        snap = self.claim(41)
        a, b = self.hosts
        definitions, created, applied = {}, [], {"triage"}
        stage = {"stage_labels": {"review": "chain/review"}}
        catalogue = f"repos/{self.slug}/labels"

        def request(method, path, body=None, **kwargs):
            if path.startswith(catalogue + "/"):
                name = unquote(path[len(catalogue) + 1:])
                if name not in definitions:
                    raise github.NotFound("no such label", 404)
                return definitions[name]
            if path == catalogue:
                self.assertEqual(method, "POST")
                created.append(body["name"])
                definitions[body["name"]] = dict(body)
                raise ConnectionError("the label was created, but the answer was lost")
            self.assertEqual(path, f"repos/{self.slug}/issues/41/labels")
            if method == "POST":
                applied.update(body["labels"])
            return [{"name": label} for label in applied]

        for host in (a, b):  # the first event may stop at the lost answer; the second one completes it
            with contextlib.suppress(shared_publisher.PendingEffect) if host is a else contextlib.nullcontext():
                Visibility(host, snap, stage, request=request).event("started", stage="review")
        self.assertEqual(created, ["chain/review"])
        self.assertEqual(applied, {"chain/review", "triage"})

    def test_heartbeat_fields_update_between_progress_comments(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        import shared_steps
        owner = SimpleNamespace(kind="issue", authority=Mock(), snapshot=Mock(), last_progress_comment=100)
        github = {"progress_update_interval_seconds": 60, "heartbeat_field_id": 3}
        ctx = SimpleNamespace(shared=SimpleNamespace(config={"github": github}), pc=SimpleNamespace(DRY=False, scrub=str))
        with patch("shared_visibility.Visibility") as visibility, patch("time.monotonic", side_effect=[110, 160]):
            shared_steps._visibility(ctx, owner, "heartbeat:1", message="active")
            shared_steps._visibility(ctx, owner, "heartbeat:2", message="active")
        self.assertEqual([c.kwargs["message"] for c in visibility.return_value.event.call_args_list], [None, "active"])
        self.assertEqual(owner.last_progress_comment, 160)

    def test_issue_metadata_follows_pr_handoff_and_keeps_original_claim(self):
        issue = self.claim(34, ResourceKind.ISSUE).record
        pr = ResourceIdentity(self.slug, ResourceKind.PR, 201)
        a, b = self.hosts
        fields = {900: "operator data"}
        changes = []
        def request(method, path, body=None, **kwargs):
            self.assertEqual(path, f"repos/{self.slug}/issues/34/issue-field-values")
            if method == "POST":
                changes.append(body)
                fields.update({item["field_id"]: item["value"] for item in body["issue_field_values"]})
            return [{"issue_field_id": key, "value": value} for key, value in fields.items()]

        config = {"stage_labels": {}, "claim_field_id": 1, "worker_field_id": 2, "pr_field_id": 3,
                  "heartbeat_field_id": 4, "branch_field_id": 5, "run_field_id": 6,
                  "issue_field_types": {"claim": "text", "heartbeat": "number"}}
        Visibility(a, a.read(issue.resource), config, request=request).event("verified")
        self.assertEqual(fields[1], str(issue.claim_id_utc_ms))
        self.assertEqual(fields[2], issue.environment_id)
        self.assertNotIn(3, fields)
        h = a.begin_handoff(issue.resource, issue.generation, issue.run_id, pr, branch="fix/issue-34",
                            operation_id="handoff-to-201")
        h = a.complete_handoff(issue.resource, issue.generation, issue.run_id, pr,
                               h.pull_request.record.generation, operation_id=h.operation_id)
        latest = b.heartbeat(pr, h.pull_request.record.generation, issue.run_id, stage="review")
        visibility = Visibility(b, latest, config, request=request)
        visibility.event("review-start")
        self.assertEqual(fields, {900: "operator data", 1: str(issue.claim_id_utc_ms), 2: issue.environment_id,
                                  3: 201, 4: latest.record.heartbeat_at_utc_ms, 5: "fix/issue-34", 6: issue.run_id})
        visibility.event("review-start")
        self.assertEqual(len(changes), 2)

    def test_last_build_slot_has_one_winner_across_clones(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from shared_capacity import reserve
        issues = [engine.acquire(ResourceIdentity(self.slug, ResourceKind.ISSUE, n), f"host-{n}", f"run-{n}")
                  for engine, n in zip(self.hosts, (1, 2), strict=True)]
        barrier = Barrier(2)
        def compete(index):
            barrier.wait(timeout=60)
            return reserve(self.hosts[index], issues[index], max_focus=4, max_open_prs=2, open_pr_count=lambda: {10})
        with ThreadPoolExecutor(2) as pool:
            winners = list(pool.map(compete, (0, 1)))
        self.assertEqual(sum(winners), 1)
        index = winners.index(True)
        winner = issues[index].record
        self.hosts[index].release(winner.resource, winner.generation, winner.run_id)
        self.assertTrue(reserve(self.hosts[1-index], issues[1-index], max_focus=4, max_open_prs=2, open_pr_count=lambda: {10}))

    def test_batch_current_members_and_lost_generation(self):
        members = [self.claim(n) for n in (1, 2)]
        auth, other = self.hosts
        batch = BatchPublisher(auth, members)
        calls = []
        send = lambda: calls.append(True) or "posted"
        self.assertEqual(batch.perform("open", "pr-create", {"pr": 1}, send), "posted")
        self.assertEqual(BatchPublisher(other, reversed(members)).perform("open", "pr-create", {"pr": 1}, send), "posted")
        self.assertEqual(calls, [True])
        state = members[0].record
        auth.release(state.resource, state.generation, state.run_id)
        with self.assertRaises(LostOwnership):
            batch.perform("merge", "pr-merge", {}, send)
        self.assertEqual(calls, [True])
        self.assertIsNone(other.read(members[1].record.resource).record.pending_effect)

    def test_same_controller_serializes_foreground_and_heartbeat_projection(self):
        from threading import Event

        owner = self.claim(62, ResourceKind.ISSUE)
        authority, other = self.hosts
        entered_send, finish_send, projection_done = Event(), Event(), Event()
        calls, outcomes, failures = [], [], []

        def foreground_send():
            calls.append("foreground")
            entered_send.set()
            if not finish_send.wait(60):
                raise TimeoutError("test did not release the foreground send")
            return {"posted": "foreground"}

        def run_foreground():
            try:
                outcomes.append(Publisher(authority, owner).perform(
                    "foreground-write", "github-state", {"field": "draft"}, foreground_send
                ))
            except Exception as exc:  # noqa: BLE001 - relay thread exceptions to the test runner
                failures.append(exc)

        def run_projection():
            try:
                outcomes.append(Publisher(authority, owner).perform(
                    "heartbeat-projection", "stage-comment", {"message": "heartbeat"},
                    lambda: calls.append("heartbeat-projection") or {"posted": "heartbeat"},
                ))
            except Exception as exc:  # noqa: BLE001 - relay thread exceptions to the test runner
                failures.append(exc)
            finally:
                projection_done.set()

        foreground = threading.Thread(target=run_foreground)
        foreground.start()
        self.assertTrue(entered_send.wait(60), "foreground provider send did not start")

        # A different clone has no local lock and must obey the remote durable
        # effect fence while the first provider request is unresolved.
        attempted = []
        with self.assertRaises(PendingEffect):
            Publisher(other, owner).perform(
                "other-host-write", "github-state", {"field": "other"},
                lambda: attempted.append(True),
            )
        self.assertEqual(attempted, [])

        projection = threading.Thread(target=run_projection)
        projection.start()
        self.assertFalse(
            projection_done.wait(0.15),
            "same-controller heartbeat projection should wait for the foreground write",
        )
        self.assertEqual(calls, ["foreground"])
        finish_send.set()
        foreground.join(60)
        projection.join(60)
        self.assertFalse(foreground.is_alive())
        self.assertFalse(projection.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(calls, ["foreground", "heartbeat-projection"])
        latest = authority.read(owner.record.resource)
        self.assertIsNone(latest.record.pending_effect)
        self.assertEqual(set(latest.record.effect_results), {"foreground-write", "heartbeat-projection"})

    def test_resource_lock_serializes_sibling_controller_processes(self):
        owner = self.claim(65, ResourceKind.ISSUE)
        authority = self.hosts[0]
        marker = self.root / "child-entered-lock"
        child_script = """
import sys
from pathlib import Path
from chain.shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority
authority = SharedAuthority(GitPushRefStore(sys.argv[1]))
resource = ResourceIdentity("sample/example", ResourceKind.ISSUE, 65)
with authority.serialize_resources((resource,)):
    Path(sys.argv[2]).write_text("entered")
"""
        with authority.serialize_resources((owner.record.resource,)):
            child = subprocess.Popen(
                [sys.executable, "-c", child_script, str(authority.store.repo_path), str(marker)],
                cwd=Path(__file__).resolve().parents[2],
            )
            time.sleep(0.2)
            self.assertFalse(marker.exists(), "sibling process bypassed the local advisory lock")
        self.assertEqual(child.wait(timeout=60), 0)
        self.assertEqual(marker.read_text(), "entered")

    def test_branch_checkpoint_promotion_and_handoff_wait_for_local_effect(self):
        from threading import Event

        authority, _other = self.hosts
        resource = ResourceIdentity(self.slug, ResourceKind.PR, 63)
        branch_ref = "refs/heads/featureA"
        owner = authority.acquire(resource, "machine-a", "run-a", owned_branch_ref=branch_ref)
        entered_send, finish_send, transition_done = Event(), Event(), Event()
        errors, transition_result = [], []

        def hold_effect():
            entered_send.set()
            if not finish_send.wait(60):
                raise TimeoutError("test did not release the provider effect")
            return {"posted": True}

        publisher = threading.Thread(target=lambda: Publisher(authority, owner).perform(
            "long-write", "github-state", {"field": "draft"}, hold_effect
        ))
        publisher.start()
        self.assertTrue(entered_send.wait(60), "provider effect did not start")

        branch_oid = authority.store.write_json({"branch": "ready"}, "branch.json")
        checkpoint_oid = authority.store.write_json({"checkpoint": "ready"}, "checkpoint.json")
        checkpoint_ref = f"refs/heads/pr-chain-staging/pr-63/{owner.record.generation}/run-a"

        def promote():
            try:
                transition_result.append(authority.guarded_update_refs(
                    resource,
                    owner.record.generation,
                    owner.record.run_id,
                    {
                        branch_ref: (None, branch_oid),
                        checkpoint_ref: (None, checkpoint_oid),
                    },
                    operation_id="promote-after-effect",
                    checkpoint_ref=checkpoint_ref,
                    checkpoint_oid=checkpoint_oid,
                ))
            except Exception as exc:  # noqa: BLE001 - relay thread exceptions to the test runner
                errors.append(exc)
            finally:
                transition_done.set()

        transition = threading.Thread(target=promote)
        transition.start()
        self.assertFalse(transition_done.wait(0.15), "branch/checkpoint promotion raced the active effect")
        finish_send.set()
        publisher.join(60)
        transition.join(60)
        self.assertEqual(errors, [])
        self.assertTrue(transition_result[0])
        self.assertEqual(authority.store.read_ref(branch_ref), branch_oid)
        self.assertEqual(authority.store.read_ref(checkpoint_ref), checkpoint_oid)

        issue = authority.acquire(
            ResourceIdentity(self.slug, ResourceKind.ISSUE, 64), "machine-a", "run-b"
        )
        pr = ResourceIdentity(self.slug, ResourceKind.PR, 64)
        pr_oid = authority.store.read_ref(pr.ref)
        handoff_started, finish_handoff_effect, handoff_done = Event(), Event(), Event()
        handoff_result = []

        def hold_issue_effect():
            handoff_started.set()
            if not finish_handoff_effect.wait(60):
                raise TimeoutError("test did not release the issue provider effect")
            return {"posted": True}

        effect_thread = threading.Thread(target=lambda: Publisher(authority, issue).perform(
            "issue-write", "github-state", {"field": "issue"}, hold_issue_effect
        ))
        effect_thread.start()
        self.assertTrue(handoff_started.wait(60), "issue provider effect did not start")

        def handoff_issue():
            try:
                handoff_result.append(authority.begin_handoff(
                    issue.record.resource,
                    issue.record.generation,
                    issue.record.run_id,
                    pr,
                    branch="featureA",
                    operation_id="handoff-after-effect",
                    pr_expected_oid=pr_oid,
                ))
            except Exception as exc:  # noqa: BLE001 - relay thread exceptions to the test runner
                errors.append(exc)
            finally:
                handoff_done.set()

        handoff_thread = threading.Thread(target=handoff_issue)
        handoff_thread.start()
        self.assertFalse(handoff_done.wait(0.15), "handoff raced the active provider effect")
        finish_handoff_effect.set()
        effect_thread.join(60)
        handoff_thread.join(60)
        self.assertFalse(effect_thread.is_alive())
        self.assertFalse(handoff_thread.is_alive())
        self.assertEqual(errors, [])
        handoff = handoff_result[0]
        completed = authority.complete_handoff(
            issue.record.resource,
            issue.record.generation,
            issue.record.run_id,
            pr,
            handoff.pull_request.record.generation,
            operation_id=handoff.operation_id,
        )
        self.assertEqual(completed.issue.record.lifecycle.value, "released")

    def test_batch_branch_and_evidence_cannot_publish_after_release(self):
        from types import SimpleNamespace

        from shared_approval import publish_screenshots
        members = [self.claim(n) for n in (13, 14)]
        a, b = self.hosts
        batch = BatchPublisher(a, members)
        ref = "refs/heads/merge-flow/batch-20261214-010000"
        branch = a.store.write_json({"batch": 1}, "manifest.json")
        self.assertTrue(batch.update_branch(ref, None, branch, operation_id="open-window"))
        self.assertEqual(b.store.read_ref(ref), branch)
        owner = SimpleNamespace(authority=a, snapshot=members[0])
        shots = self.root / "screens"
        shots.mkdir()
        (shots / "proof.png").write_bytes(b"fixture")
        head = "c" * 40
        commit, directory = publish_screenshots(owner, 13, head, shots)
        output = subprocess.check_output(["git", "-C", str(a.store.repo_path), "show", f"{commit}:{directory}/proof.png"])
        self.assertEqual(output, b"fixture")
        self.assertEqual(publish_screenshots(owner, 13, head, shots), (commit, directory))
        self.assertTrue(batch.delete_branch(ref, branch, operation_id="retire-window"))
        self.assertIsNone(b.store.read_ref(ref))
        first = members[0].record
        a.release(first.resource, first.generation, first.run_id)
        with self.assertRaises(RuntimeError):
            publish_screenshots(owner, 13, head, shots)
        with self.assertRaises(LostOwnership):
            batch.update_branch(ref, None, branch, operation_id="old-window")
        self.assertIsNone(b.store.read_ref(ref))

    def test_lost_pr_creation_receipt_survives_controller_restart(self):
        from shared_publisher import (
            Confirmed,
            PendingEffect,
            Publisher,
            Unknown,
            create_pull_request,
            reconcile_pending_command,
        )
        snap = self.claim(34, ResourceKind.ISSUE)
        a, b = self.hosts
        sent, server = [], []
        command = ["gh", "pr", "create", "-R", self.slug, "--base", "main", "--head", "fix/issue-34",
                   "--title", "fixture", "--body", "Fixes #34"]
        def send(argv):
            text = Path(argv[argv.index("--body-file") + 1]).read_text()
            server.append(text)
            sent.append(True)
            raise ConnectionError("reply lost")
        with self.assertRaises(PendingEffect):
            create_pull_request(Publisher(a, snap), command, send, operation_id="create-test",
                                app_slug="controller", lookup=lambda _: Unknown)
        def lookup(details):
            self.assertEqual(details["head"], "fix/issue-34")
            self.assertIn(details["marker"], server[0].splitlines())
            return Confirmed({"stdout": "https://github.com/sample/example/pull/56\n", "returncode": 0})
        self.assertTrue(reconcile_pending_command(b, b.read(snap.record.resource), lookup=lookup))
        receipt = create_pull_request(Publisher(b, snap), command, send, operation_id="create-test",
                                      app_slug="controller", lookup=lookup)
        self.assertEqual(receipt.stdout.strip().split("/")[-1], "56")
        self.assertEqual(sent, [True])

    def test_create_pr_validates_body_before_claiming_write_and_confirms_receipt(self):
        from shared_publisher import (
            PendingEffect,
            Publisher,
            Unknown,
            create_pull_request,
        )

        owner = self.claim(34, ResourceKind.ISSUE)
        authority = self.hosts[0]
        cmd = ["gh", "pr", "create", "-R", self.slug, "--base", "main", "--head", "fix/issue-34"]
        publisher = Publisher(authority, owner)
        sent = []

        def wrong_repository(argv):
            sent.append(Path(argv[-1]).read_text())
            return subprocess.CompletedProcess(argv, 0, "https://github.com/sample/other/pull/56\n", "")

        for flags, error in [(["--body-file", str(self.root / "missing.md")], FileNotFoundError),
                             (["--body-file", "-"], ValueError),
                             (["--body", "a", "-b", "b"], ValueError)]:
            with self.subTest(flags=flags), self.assertRaises(error):
                create_pull_request(publisher, cmd + flags, wrong_repository, operation_id="create")
        self.assertIsNone(authority.read(owner.record.resource).record.pending_effect)
        self.assertEqual(sent, [])
        for _ in range(2):
            with self.assertRaises(PendingEffect):
                create_pull_request(publisher, cmd + ["--body", "Fixes #34"], wrong_repository,
                                    operation_id="create", app_slug="controller", lookup=lambda details: Unknown)
        self.assertEqual(len(sent), 1)
        self.assertIn("Fixes #34", sent[0])
        self.assertEqual(authority.read(owner.record.resource).record.pending_effect["operation_id"], "create")

    def test_pr_create_reconciliation_requires_the_original_author(self):
        from unittest.mock import patch

        from shared_publisher import Confirmed, Unknown, _find_created_pr
        intent = {"repository": self.slug, "head": "feature", "base": "main", "marker": "<!-- receipt -->"}
        pr = {"base": {"ref": "main"}, "head": {"ref": "feature", "repo": {"full_name": self.slug}},
              "user": {"login": "replacement"}, "body": intent["marker"],
              "html_url": f"https://github.com/{self.slug}/pull/10"}
        def api(*args, **kwargs):
            return subprocess.CompletedProcess(args, 0, json.dumps([[pr]]), "")
        with patch("github.run", side_effect=api):
            self.assertIs(_find_created_pr({**intent, "login": "original"}), Unknown)
            self.assertIsInstance(_find_created_pr({**intent, "login": "replacement"}), Confirmed)
            pr["user"] = {"login": "agent[bot]", "type": "Bot"}
            self.assertIsInstance(_find_created_pr({**intent, "app_slug": "agent"}), Confirmed)

    def test_batch_timeline_post_retries_after_a_day(self):
        import shared_timeline
        from shared_publisher import PendingEffect as PublisherPendingEffect

        now = [1_800_000_000_000]
        for authority in self.hosts:
            authority._utc_ms_clock = lambda now=now: now[0]
        members = [self.claim(801), self.claim(802)]
        publisher = BatchPublisher(self.hosts[0], members)
        argv = ["gh", "pr", "comment", "801", "-R", self.slug, "--body", "batch audit"]
        sends = []
        url = f"https://github.com/{self.slug}/pull/801#issuecomment-1801"

        def read(path, pages=False, env=None):
            if path == "user":
                return {"login": "controller"}
            self.assertTrue(pages)
            return []

        def send(args):
            sends.append(args)
            if len(sends) == 1:
                raise ConnectionError("reply lost")
            return subprocess.CompletedProcess(args, 0, url + "\n", "")

        with self.assertRaises(PublisherPendingEffect):
            shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                    operation_id="batch-timeline", read=read)
        self.assertEqual(len(sends), 1)

        now[0] += 24 * 60 * 60 * 1000
        receipt = shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                          operation_id="batch-timeline", read=read)

        self.assertEqual(receipt.stdout.strip(), url)
        self.assertEqual(len(sends), 2)
        for member in members:
            current = self.hosts[0].read(member.record.resource)
            self.assertIn("batch-timeline", current.record.effect_results)

    def test_legacy_batch_timeline_without_body_retries_after_a_day(self):
        import hashlib
        from dataclasses import replace
        from unittest.mock import patch

        import shared_timeline
        from shared_publisher import Unknown, reconcile_pending_command

        authority = self.hosts[0]
        members = [self.claim(807), self.claim(808)]
        operation_id, body = "legacy-batch", "legacy batch audit"
        digest = hashlib.sha256(json.dumps(
            [self.slug, "pr", "comment", 807, operation_id, body]
        ).encode()).hexdigest()
        details = {
            "repository": self.slug,
            "action": "comment",
            "number": 807,
            "marker": f"<!-- pr-chain-publication:{digest} -->",
            "login": "controller",
        }
        BatchPublisher(authority, members).authority.begin_effect(
            None, operation_id, "github-timeline", details
        )
        for member in members:
            current = authority.read(member.record.resource)
            legacy = {
                key: value
                for key, value in current.record.pending_effect.items()
                if key != "started_at_utc_ms"
            }
            self.assertTrue(authority._commit_one(
                current, replace(current.record, pending_effect=legacy)
            ))

        snapshots = [authority.read(member.record.resource) for member in members]
        now = [max(authority.store.commit_time_utc_ms(snapshot.oid) for snapshot in snapshots)
               + 24 * 60 * 60 * 1000]
        for host in self.hosts:
            host._utc_ms_clock = lambda now=now: now[0]
        argv = ["gh", "pr", "comment", "807", "-R", self.slug, "--body", body]
        url = f"https://github.com/{self.slug}/pull/807#issuecomment-1807"
        sends = []

        def read(path, pages=False, env=None):
            return {"login": "controller"} if path == "user" else []

        def send(args):
            sends.append(args)
            return subprocess.CompletedProcess(args, 0, url + "\n", "")

        with patch.object(shared_timeline, "observe", return_value=Unknown):
            self.assertTrue(reconcile_pending_command(authority, snapshots[0]))
        receipt = shared_timeline.publish(
            BatchPublisher(authority, snapshots), argv, send, repo=self.slug,
            operation_id=operation_id, read=read,
        )

        self.assertEqual(receipt.stdout.strip(), url)
        self.assertEqual(len(sends), 1)
        for member in members:
            current = authority.read(member.record.resource)
            self.assertIn(operation_id, current.record.effect_results)

    def test_legacy_batch_timeline_age_survives_member_heartbeat(self):
        from dataclasses import replace

        import shared_timeline
        from shared_publisher import PendingEffect as PublisherPendingEffect

        authority = self.hosts[0]
        now = [1_800_000_000_000]
        for host in self.hosts:
            host._utc_ms_clock = lambda now=now: now[0]
        members = [self.claim(809), self.claim(810)]
        argv = ["gh", "pr", "comment", "809", "-R", self.slug, "--body", "legacy batch audit"]
        url = f"https://github.com/{self.slug}/pull/809#issuecomment-1809"
        sends = []

        def read(path, pages=False, env=None):
            return {"login": "controller"} if path == "user" else []

        def send(args):
            sends.append(args)
            if len(sends) == 1:
                raise ConnectionError("reply lost")
            return subprocess.CompletedProcess(args, 0, url + "\n", "")

        with self.assertRaises(PublisherPendingEffect):
            shared_timeline.publish(
                BatchPublisher(authority, members), argv, send, repo=self.slug,
                operation_id="legacy-batch-heartbeat", read=read,
            )

        commit_times = {}
        for member in members:
            current = authority.read(member.record.resource)
            legacy = {
                key: value
                for key, value in current.record.pending_effect.items()
                if key != "started_at_utc_ms"
            }
            self.assertTrue(authority._commit_one(
                current, replace(current.record, pending_effect=legacy)
            ))
            current = authority.read(member.record.resource)
            commit_times[current.oid] = now[0]
        authority.store.commit_time_utc_ms = lambda oid: commit_times[oid]

        now[0] += 20 * 60 * 60 * 1000
        current = authority.read(members[0].record.resource)
        authority.heartbeat(
            current.record.resource, current.record.generation, current.record.run_id, sequence=1
        )
        current = authority.read(members[0].record.resource)
        commit_times[current.oid] = now[0]

        now[0] += 5 * 60 * 60 * 1000
        current_members = [authority.read(member.record.resource) for member in members]
        receipt = shared_timeline.publish(
            BatchPublisher(authority, current_members), argv, send, repo=self.slug,
            operation_id="legacy-batch-heartbeat", read=read,
        )

        self.assertEqual(receipt.stdout.strip(), url)
        self.assertEqual(len(sends), 2)
        for member in members:
            current = authority.read(member.record.resource)
            self.assertIn("legacy-batch-heartbeat", current.record.effect_results)

    def test_preexisting_legacy_batch_heartbeat_preserves_retry_age(self):
        from dataclasses import replace

        import shared_timeline
        from shared_publisher import PendingEffect as PublisherPendingEffect

        authority = self.hosts[0]
        now = [1_800_000_000_000]
        for host in self.hosts:
            host._utc_ms_clock = lambda now=now: now[0]
        members = [self.claim(811), self.claim(812)]
        argv = ["gh", "pr", "comment", "811", "-R", self.slug, "--body", "old batch audit"]
        url = f"https://github.com/{self.slug}/pull/811#issuecomment-1811"
        sends = []

        def read(path, pages=False, env=None):
            return {"login": "controller"} if path == "user" else []

        def send(args):
            sends.append(args)
            if len(sends) == 1:
                raise ConnectionError("reply lost")
            return subprocess.CompletedProcess(args, 0, url + "\n", "")

        with self.assertRaises(PublisherPendingEffect):
            shared_timeline.publish(
                BatchPublisher(authority, members), argv, send, repo=self.slug,
                operation_id="legacy-preexisting-batch-heartbeat", read=read,
            )

        commit_times = {}
        for member in members:
            current = authority.read(member.record.resource)
            legacy = {
                key: value
                for key, value in current.record.pending_effect.items()
                if key != "started_at_utc_ms"
            }
            self.assertTrue(authority._commit_one(
                current, replace(current.record, pending_effect=legacy)
            ))
            current = authority.read(member.record.resource)
            commit_times[current.oid] = now[0]
        authority.store.commit_time_utc_ms = lambda oid: commit_times[oid]

        now[0] += 20 * 60 * 60 * 1000
        current = authority.read(members[0].record.resource)
        old_heartbeat = replace(
            current.record,
            heartbeat_sequence=1,
            heartbeat_at_utc_ms=now[0],
            operation_id="legacy-heartbeat",
        )
        self.assertTrue(authority._commit_one(current, old_heartbeat))
        current = authority.read(members[0].record.resource)
        commit_times[current.oid] = now[0]

        now[0] += 5 * 60 * 60 * 1000
        current_members = [authority.read(member.record.resource) for member in members]
        receipt = shared_timeline.publish(
            BatchPublisher(authority, current_members), argv, send, repo=self.slug,
            operation_id="legacy-preexisting-batch-heartbeat", read=read,
        )

        self.assertEqual(receipt.stdout.strip(), url)
        self.assertEqual(len(sends), 2)
        for member in members:
            current = authority.read(member.record.resource)
            self.assertIn("legacy-preexisting-batch-heartbeat", current.record.effect_results)

    def test_single_claim_cannot_retry_expired_batch_timeline_effect(self):
        import shared_timeline
        from shared_publisher import PendingEffect as PublisherPendingEffect
        from shared_publisher import Publisher

        now = [1_800_000_000_000]
        for authority in self.hosts:
            authority._utc_ms_clock = lambda now=now: now[0]
        members = [self.claim(803), self.claim(804)]
        batch = BatchPublisher(self.hosts[0], members)
        argv = ["gh", "pr", "comment", "803", "-R", self.slug, "--body", "batch audit"]
        sends = []

        def read(path, pages=False, env=None):
            return {"login": "controller"} if path == "user" else []

        def send(args):
            sends.append(args)
            if len(sends) == 1:
                raise ConnectionError("reply lost")
            return subprocess.CompletedProcess(
                args, 0, f"https://github.com/{self.slug}/pull/803#issuecomment-1803\n", ""
            )

        with self.assertRaises(PublisherPendingEffect):
            shared_timeline.publish(batch, argv, send, repo=self.slug,
                                    operation_id="single-batch-timeline", read=read)
        now[0] += 24 * 60 * 60 * 1000
        current = self.hosts[1].read(members[0].record.resource)
        with self.assertRaises(PublisherPendingEffect):
            shared_timeline.publish(Publisher(self.hosts[1], current), argv, send, repo=self.slug,
                                    operation_id="single-batch-timeline", read=read)

        self.assertEqual(len(sends), 1)
        for member in members:
            current = self.hosts[1].read(member.record.resource)
            self.assertIsNotNone(current.record.pending_effect)
            self.assertNotIn("single-batch-timeline", current.record.effect_results)

    def test_expired_batch_timeline_keeps_all_members_pending_until_late_receipt(self):
        from unittest.mock import patch

        import shared_timeline
        from shared_publisher import Confirmed, PendingEffect, reconcile_pending_command

        now = [1_800_000_000_000]
        for authority in self.hosts:
            authority._utc_ms_clock = lambda now=now: now[0]
        members = [self.claim(805), self.claim(806)]
        publisher = BatchPublisher(self.hosts[0], members)
        argv = ["gh", "pr", "comment", "805", "-R", self.slug, "--body", "late batch audit"]
        url = f"https://github.com/{self.slug}/pull/805#issuecomment-1805"

        def read(path, pages=False, env=None):
            return {"login": "controller"} if path == "user" else []

        def send(args):
            raise ConnectionError("reply lost")

        with self.assertRaises(PendingEffect):
            shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                    operation_id="late-batch-timeline", read=read)
        now[0] += 24 * 60 * 60 * 1000
        pending = self.hosts[1].read(members[0].record.resource)
        with patch.object(shared_timeline, "observe", return_value=shared_timeline.Unknown):
            self.assertTrue(reconcile_pending_command(self.hosts[1], pending))

        current = [self.hosts[1].read(member.record.resource) for member in members]
        self.assertTrue(all(item.record.pending_effect is not None for item in current))
        with patch.object(shared_timeline, "observe", return_value=Confirmed({
                "stdout": url + "\n", "returncode": 0})):
            self.assertTrue(reconcile_pending_command(self.hosts[1], current[1]))
        for member in members:
            final = self.hosts[1].read(member.record.resource)
            self.assertIsNone(final.record.pending_effect)
            self.assertIn("late-batch-timeline", final.record.effect_results)

    def test_unconfirmed_timeline_post_retries_after_a_day_and_confirms_late_posts(self):
        import shared_timeline
        from shared_publisher import PendingEffect, Publisher

        retry_delay_ms = 24 * 60 * 60 * 1000
        for number, scenario in ((70, "never"), (71, "late"), (72, "recent")):
            with self.subTest(scenario=scenario):
                snapshot = self.claim(number)
                authority = self.hosts[0]
                recovery_authority = self.hosts[1]
                now = [1_800_000_000_000]
                authority._utc_ms_clock = lambda now=now: now[0]
                recovery_authority._utc_ms_clock = lambda now=now: now[0]
                rows, sends = [], []
                url = f"https://github.com/{self.slug}/pull/{number}#issuecomment-{number + 1000}"
                argv = ["gh", "pr", "comment", str(number), "-R", self.slug,
                        "--body", "audit started — café"]

                def read(path, pages=False, env=None, *, rows=rows):
                    if path == "user":
                        return {"login": "controller"}
                    self.assertTrue(pages)
                    return rows

                def send(args, *, scenario=scenario, sends=sends, rows=rows, url=url):
                    body = Path(args[args.index("--body-file") + 1]).read_text()
                    sends.append(body)
                    if len(sends) == 1:
                        raise ConnectionError("reply lost")
                    if scenario == "never":
                        rows.append({"user": {"login": "controller"}, "body": body, "html_url": url})
                        return subprocess.CompletedProcess(args, 0, url + "\n", "")
                    raise AssertionError("a confirmed or recent post must not be resent")

                publisher = Publisher(authority, snapshot)
                with self.assertRaises(PendingEffect):
                    shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                            operation_id=f"timeline-{number}", read=read)
                pending_snapshot = recovery_authority.read(snapshot.record.resource)
                pending = pending_snapshot.record.pending_effect
                self.assertEqual(pending["started_at_utc_ms"], now[0])
                self.assertEqual(pending["details"]["body"], "audit started — café")
                publisher = Publisher(recovery_authority, pending_snapshot)

                if scenario == "never":
                    now[0] += retry_delay_ms
                    receipt = shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                                      operation_id=f"timeline-{number}", read=read)
                    self.assertEqual(receipt.stdout.strip(), url)
                    self.assertEqual(len(sends), 2)
                    self.assertEqual(len(rows), 1)
                elif scenario == "late":
                    rows.append({"user": {"login": "controller"}, "body": sends[0], "html_url": url})
                    receipt = shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                                      operation_id=f"timeline-{number}", read=read)
                    self.assertEqual(receipt.stdout.strip(), url)
                    self.assertEqual(len(sends), 1)
                else:
                    now[0] += retry_delay_ms - 1
                    with self.assertRaises(PendingEffect):
                        shared_timeline.publish(publisher, argv, send, repo=self.slug,
                                                operation_id=f"timeline-{number}", read=read)
                    self.assertEqual(len(sends), 1)

    def test_expired_unknown_timeline_confirms_late_post_without_resending(self):
        from unittest.mock import patch

        import shared_timeline
        from shared_publisher import (
            PendingEffect,
            Publisher,
            Unknown,
            reconcile_pending_command,
        )

        authority = self.hosts[0]
        now = [1_800_000_000_000]
        authority._utc_ms_clock = lambda now=now: now[0]
        snapshot = self.claim(807)
        rows, sends = [], []
        argv = ["gh", "pr", "comment", "807", "-R", self.slug, "--body", "late single audit"]
        url = f"https://github.com/{self.slug}/pull/807#issuecomment-1807"

        def read(path, pages=False, env=None):
            return {"login": "controller"} if path == "user" else rows

        def send(args):
            body = Path(args[args.index("--body-file") + 1]).read_text()
            sends.append(body)
            if len(sends) == 1:
                raise ConnectionError("reply lost")
            rows.append({"user": {"login": "controller"}, "body": body, "html_url": url})
            return subprocess.CompletedProcess(args, 0, url + "\n", "")

        with self.assertRaises(PendingEffect):
            shared_timeline.publish(Publisher(authority, snapshot), argv, send, repo=self.slug,
                                    operation_id="late-single-timeline", read=read)
        now[0] += 24 * 60 * 60 * 1000
        with patch.object(shared_timeline, "observe", return_value=Unknown):
            self.assertTrue(reconcile_pending_command(authority, authority.read(snapshot.record.resource)))
        rows.append({"user": {"login": "controller"}, "body": sends[0], "html_url": url})

        receipt = shared_timeline.publish(Publisher(authority, authority.read(snapshot.record.resource)), argv,
                                          send, repo=self.slug, operation_id="late-single-timeline", read=read)
        self.assertEqual(receipt.stdout.strip(), url)
        self.assertEqual(len(sends), 1)
        self.assertEqual(len(rows), 1)

    def test_legacy_timeline_age_survives_a_later_heartbeat(self):
        from dataclasses import replace

        authority = self.hosts[0]
        now = [1_800_000_000_000]
        authority._utc_ms_clock = lambda: now[0]
        snapshot = self.claim(830)
        details = {
            "repository": self.slug,
            "action": "comment",
            "number": 830,
            "marker": "<!-- old -->",
        }
        authority.begin_effect(snapshot, "legacy-heartbeat", "github-timeline", details)
        current = authority.read(snapshot.record.resource)
        legacy = {
            key: value
            for key, value in current.record.pending_effect.items()
            if key != "started_at_utc_ms"
        }
        self.assertTrue(authority._commit_one(
            current, replace(current.record, pending_effect=legacy)
        ))
        current = authority.read(snapshot.record.resource)
        commit_times = {current.oid: now[0]}
        authority.store.commit_time_utc_ms = lambda oid: commit_times[oid]

        now[0] += 20 * 60 * 60 * 1000
        current = authority.heartbeat(
            current.record.resource,
            current.record.generation,
            current.record.run_id,
            sequence=1,
        )
        commit_times[current.oid] = now[0]
        now[0] += 5 * 60 * 60 * 1000

        self.assertTrue(authority.expire_pending_timeline_effect(
            current, "legacy-heartbeat", 24 * 60 * 60 * 1000
        ))

    def test_two_recovery_passes_reserve_only_one_timeline_retry(self):
        import shared_timeline
        from shared_publisher import PendingEffect, Publisher

        snapshot = self.claim(74)
        first_authority = self.hosts[0]
        now = [1_800_000_000_000]
        for authority in self.hosts:
            authority._utc_ms_clock = lambda now=now: now[0]
        rows, sends, outcomes = [], [], []
        retrying = [False]
        barrier = threading.Barrier(2)
        url = f"https://github.com/{self.slug}/pull/74#issuecomment-1074"
        argv = ["gh", "pr", "comment", "74", "-R", self.slug, "--body", "audit started"]

        def read(path, pages=False, env=None):
            if path == "user":
                return {"login": "controller"}
            if retrying[0]:
                barrier.wait(timeout=120)
            return rows

        def send(args):
            body = Path(args[args.index("--body-file") + 1]).read_text()
            sends.append(body)
            if len(sends) == 1:
                raise ConnectionError("reply lost")
            rows.append({"user": {"login": "controller"}, "body": body, "html_url": url})
            return subprocess.CompletedProcess(args, 0, url + "\n", "")

        with self.assertRaises(PendingEffect):
            shared_timeline.publish(Publisher(first_authority, snapshot), argv, send, repo=self.slug,
                                    operation_id="timeline-concurrent", read=read)
        now[0] += 24 * 60 * 60 * 1000
        retrying[0] = True

        def recover(authority):
            try:
                current = authority.read(snapshot.record.resource)
                shared_timeline.publish(Publisher(authority, current), argv, send, repo=self.slug,
                                        operation_id="timeline-concurrent", read=read)
            except PendingEffect:
                outcomes.append("still-pending")
            else:
                outcomes.append("confirmed")

        workers = [threading.Thread(target=recover, args=(authority,)) for authority in self.hosts]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=120)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(outcomes), 2)
        self.assertIn("confirmed", outcomes)
        self.assertTrue(set(outcomes).issubset({"confirmed", "still-pending"}))
        self.assertEqual(len(sends), 2)
        self.assertEqual(len(rows), 1)

    def test_old_timeline_effect_expires_from_its_claim_commit_time(self):
        from dataclasses import replace
        from unittest.mock import patch

        import shared_timeline
        from shared_publisher import Unknown, reconcile_pending_command

        snapshot = self.claim(73)
        authority = self.hosts[0]
        details = {"repository": self.slug, "action": "comment", "number": 73,
                   "marker": "<!-- old publication -->", "login": "controller"}
        authority.begin_effect(snapshot, "timeline-old", "github-timeline", details)
        current = authority.read(snapshot.record.resource)
        old_pending = {key: value for key, value in current.record.pending_effect.items()
                       if key != "started_at_utc_ms"}
        self.assertTrue(authority._commit_one(current, replace(current.record, pending_effect=old_pending)))
        legacy = authority.read(snapshot.record.resource)
        commit_seconds = subprocess.run(
            ["git", "-C", str(authority.store.repo_path), "show", "-s", "--format=%ct", legacy.oid],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        retry_delay_ms = 24 * 60 * 60 * 1000
        now = [int(commit_seconds) * 1000 + retry_delay_ms - 1]
        authority._utc_ms_clock = lambda now=now: now[0]
        with patch.object(shared_timeline, "observe", return_value=Unknown):
            self.assertFalse(reconcile_pending_command(authority, legacy))
            now[0] += 1
            self.assertTrue(reconcile_pending_command(authority, legacy))
        current = authority.read(snapshot.record.resource).record.pending_effect
        self.assertEqual(current["operation_id"], "timeline-old")
        self.assertEqual(current["details"]["marker"], "<!-- old publication -->")

    def test_scout_issue_and_gate_comment_recover_receipts_after_lost_reply(self):
        from unittest.mock import patch

        import shared_timeline
        from shared_publisher import PendingEffect, Publisher, reconcile_pending_command

        snap = self.claim(34, ResourceKind.ISSUE)
        a, b = self.hosts
        for action in ("create", "comment"):
            argv = (["gh", "issue", "create", "--title", "fixture"] if action == "create" else
                    ["gh", "pr", "comment", "56"])
            argv += ["-R", self.slug, "--body", "stage started"]
            url = f"https://github.com/{self.slug}/" + ("issues/123" if action == "create"
                                                         else "pull/56#issuecomment-789")
            rows, sends = [], []
            def read(path, pages=False, env=None, *, rows=rows):
                if path == "user":
                    return {"login": "controller"}
                self.assertTrue(pages)
                return rows
            def send(args, *, sends=sends, rows=rows, url=url):
                body = Path(args[args.index("--body-file") + 1]).read_text()
                sends.append(body)
                rows.append({"user": {"login": "unrelated"}, "body": body, "html_url": url})
                raise ConnectionError("reply lost")
            with self.assertRaises(PendingEffect):
                shared_timeline.publish(Publisher(a, snap), argv, send, repo=self.slug, operation_id=action, read=read)
            remote = b.read(snap.record.resource)
            actual_observe = shared_timeline.observe
            with patch.object(shared_timeline, "observe", lambda d, observe=actual_observe, reader=read: observe(d, read=reader)):
                self.assertFalse(reconcile_pending_command(b, remote))
                rows.append({**rows[0], "user": {"login": "controller"}})
                self.assertTrue(reconcile_pending_command(b, remote))
            receipt = shared_timeline.publish(Publisher(b, snap), argv, send, repo=self.slug, operation_id=action,
                                              read=read)
            self.assertEqual(receipt.stdout.strip(), url)
            self.assertEqual(len(sends), 1)

    def test_cli_state_changes_recover_from_provider_without_repeating_partial_commands(self):
        from unittest.mock import patch

        import github
        from shared_publisher import (
            PendingEffect,
            Publisher,
            _state_details,
            publish_state_change,
            reconcile_pending_command,
        )

        snap = self.claim(34)
        a, b = self.hosts
        command = ["gh", "pr", "edit", "34", "-R", self.slug, "--remove-label", "chain/needs-person"]
        self.assertIsNone(_state_details(command + ["--title", "another edit"], self.slug))
        self.assertIsNone(_state_details(["gh", "pr", "close", "34", "-R", self.slug, "--delete-branch"], self.slug))
        labels = ["chain/needs-person", "bug"]
        calls = []
        def send():
            calls.append(True)
            raise ConnectionError("reply lost")
        def read(*args, **kwargs):
            return subprocess.CompletedProcess([], 0, json.dumps({"labels": [{"name": name} for name in labels]}), "")
        with patch.object(github, "run", read):
            with self.assertRaises(PendingEffect):
                publish_state_change(Publisher(a, snap), command, send, repo=self.slug, operation_id="clear-blocker")
            pending = b.read(snap.record.resource)
            self.assertFalse(reconcile_pending_command(b, pending))
            labels.remove("chain/needs-person")
            self.assertTrue(reconcile_pending_command(b, pending))
            receipt = publish_state_change(Publisher(b, snap), command, send, repo=self.slug, operation_id="clear-blocker")
        self.assertEqual(receipt.returncode, 0)
        self.assertEqual(calls, [True])
        self.assertEqual(labels, ["bug"])

    def test_landing_requires_reviewed_head_and_live_pr_owner_on_every_write(self):
        from unittest.mock import patch

        import github
        from shared_landing import run
        from shared_publisher import Publisher

        snap = self.claim(34)
        a, _ = self.hosts
        publisher = Publisher(a, snap)
        head = "a" * 40
        approval = ["api", "-X", "POST", f"repos/{self.slug}/pulls/34/reviews", "-f", "event=APPROVE"]
        with patch.object(github, "guard_for"), patch.object(github, "run") as send:
            send.return_value = subprocess.CompletedProcess([], 0, "", "")
            with self.assertRaisesRegex(ValueError, "reviewed head"):
                run(publisher, self.slug, 34, head, "reviewer", approval, {}, base="main")
            send.assert_not_called()
            run(publisher, self.slug, 34, head, "reviewer", approval + ["-f", "commit_id=" + head], {}, base="main")
            self.assertEqual(send.call_count, 1)
            a.release(snap.record.resource, snap.record.generation, snap.record.run_id)
            with self.assertRaises(LostOwnership):
                run(publisher, self.slug, 34, head, "merger",
                    ["pr", "merge", "34", "-R", self.slug, "--merge", "--match-head-commit", head], {}, base="main")
            self.assertEqual(send.call_count, 1)

    def test_landing_merge_cli_refusal_clears_and_allows_new_head_retry(self):
        from unittest.mock import patch

        import github
        from shared_landing import run
        from shared_publisher import Publisher

        snap = self.claim(34)
        publisher = Publisher(self.hosts[0], snap)
        first_head, next_head = "a" * 40, "b" * 40
        args = ["pr", "merge", "34", "-R", self.slug, "--merge", "--match-head-commit", first_head]
        refusal = (f"X Pull request {self.slug}#34 is not mergeable: the head branch is not up to date "
                   "with the base branch.")
        merge_calls = []
        current_head = [first_head]
        merged = [False]

        def gh_run(command, **_kwargs):
            if command[:2] == ["pr", "merge"]:
                merge_calls.append(command)
                if len(merge_calls) == 1:
                    return subprocess.CompletedProcess(command, 1, "", refusal)
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[:2] == ["api", f"repos/{self.slug}/pulls/34"]:
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    "base": {"ref": "main"}, "head": {"sha": current_head[0]},
                    "merged": merged[0], "state": "open" if not merged[0] else "closed",
                }), "")
            raise AssertionError(command)

        with (
            patch.object(github, "guard_for"),
            patch.object(github, "run", side_effect=gh_run),
            self.assertRaises(github.GitHubError),
        ):
            run(publisher, self.slug, 34, first_head, "merger", args, {}, base="main")
        self.assertIsNone(self.hosts[0].read(snap.record.resource).record.pending_effect)
        current_head[0] = next_head
        merged[0] = True
        next_args = [*args[:-1], next_head]
        with patch.object(github, "guard_for"), patch.object(github, "run", side_effect=gh_run):
            result = run(publisher, self.slug, 34, next_head, "merger", next_args, {}, base="main")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(merge_calls), 2)

    def test_pending_merge_clears_when_open_pr_head_changes(self):
        from unittest.mock import patch

        import github
        from shared_landing import run
        from shared_publisher import Publisher

        snap = self.claim(35)
        publisher = Publisher(self.hosts[0], snap)
        head = "a" * 40
        args = ["pr", "merge", "35", "-R", self.slug, "--merge", "--match-head-commit", head]

        def gh_run(command, **_kwargs):
            if command[:2] == ["pr", "merge"]:
                raise ConnectionError("connection reset")
            if command[:2] == ["api", f"repos/{self.slug}/pulls/35"]:
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    "base": {"ref": "main"}, "head": {"sha": "b" * 40},
                    "merged": False, "state": "open",
                }), "")
            raise AssertionError(command)

        with (
            patch.object(github, "guard_for"),
            patch.object(github, "run", side_effect=gh_run),
            self.assertRaises(github.GitHubError),
        ):
            run(publisher, self.slug, 35, head, "merger", args, {}, base="main")

        self.assertIsNone(self.hosts[0].read(snap.record.resource).record.pending_effect)

    def test_pending_merge_stays_unknown_after_disconnect_or_server_error(self):
        from unittest.mock import patch

        import github
        from shared_landing import run
        from shared_publisher import PendingEffect as PublisherPendingEffect
        from shared_publisher import Publisher

        for number, failure in (
            (36, ConnectionError("connection reset")),
            (37, subprocess.CompletedProcess([], 1, "", "HTTP 500 Internal Server Error")),
        ):
            with self.subTest(failure=type(failure).__name__):
                snap = self.claim(number)
                publisher = Publisher(self.hosts[0], snap)
                head = "a" * 40
                args = ["pr", "merge", str(number), "-R", self.slug, "--merge", "--match-head-commit", head]

                def gh_run(command, *, failure=failure, number=number, head=head, **_kwargs):
                    if command[:2] == ["pr", "merge"]:
                        if isinstance(failure, Exception):
                            raise failure
                        return failure
                    if command[:2] == ["api", f"repos/{self.slug}/pulls/{number}"]:
                        return subprocess.CompletedProcess(command, 0, json.dumps({
                            "base": {"ref": "main"}, "head": {"sha": head},
                            "merged": False, "state": "open",
                        }), "")
                    raise AssertionError(command)

                with (
                    patch.object(github, "guard_for"),
                    patch.object(github, "run", side_effect=gh_run),
                    self.assertRaises(PublisherPendingEffect),
                ):
                    run(publisher, self.slug, number, head, "merger", args, {}, base="main")

                self.assertIsNotNone(self.hosts[0].read(snap.record.resource).record.pending_effect)

    def test_batch_land_helper_checks_every_member_and_the_batch_head(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        from shared_landing import publisher_from_context, worker_context
        from shared_publisher import PendingEffect

        members = [self.claim(n) for n in (4, 8)]
        a, b = self.hosts
        head = "f" * 40
        batch = BatchPublisher(a, members)
        context = worker_context(None, batch, self.slug, 44, head)
        config = SimpleNamespace(SHARED_CONFIG={}, CFG=SimpleNamespace(checkout=b.store.repo_path,
                                                                     batch_branch_prefix="merge-flow/batch"))
        with patch.object(SharedAuthority, "from_config", return_value=b):
            with self.assertRaisesRegex(ValueError, "another PR or head"):
                publisher_from_context(config, context, self.slug, 44, "d" * 40)
            actual = publisher_from_context(config, context, self.slug, 44, head)
            self.assertEqual([s.record.resource.number for s in actual.authority.members], [4, 8])
            lost = members[1].record
            a.release(lost.resource, lost.generation, lost.run_id)
            with self.assertRaises(PendingEffect):
                publisher_from_context(config, context, self.slug, 44, head)

    def test_discovery_across_clones_last_seen_and_staleness(self):
        section = {"discovery": {"enabled": True, "registry": {"ref": "refs/heads/pr-chain-state/environments",
                                                                 "file": "environments.json"}}}
        a, b = [self.root / (name + ".json") for name in ("a", "b")]
        for file in (a, b):
            file.write_text(json.dumps(section))
        def update(index, name, path, now, policy="a" * 64):
            return register(self.hosts[index].store, self.slug, name, path, now_ms=now,
                            refresh_seconds=10, stale_after_seconds=30, policy_sha256=policy)
        self.assertEqual(len(update(0, "a", a, 1000)), 1)
        rows = update(1, "b", b, 2000)
        self.assertEqual([r["id"] for r in rows], ["a", "b"])
        self.assertEqual(update(0, "a", a, 3000), rows)
        new_policy = update(0, "a", a, 4000, "b" * 64)
        self.assertEqual([r["policy_sha256"] for r in new_policy], ["b" * 64, "a" * 64])
        self.assertEqual(update(1, "b", b, 4500), new_policy)
        rows = update(0, "a", a, 33000)
        self.assertEqual([r["status"] for r in rows], ["active", "stale"])
        self.assertEqual(json.loads(a.read_text())["records"], rows)


if __name__ == "__main__":
    unittest.main()
