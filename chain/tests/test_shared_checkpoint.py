"""Direct stdlib tests for isolated checkpoints and worker liveness."""

from __future__ import annotations

import json
import hashlib
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
import shared_steps
from shared_authority import (
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_checkpoint import (
    CheckpointIntegrityError,
    CheckpointPolicyError,
    OwnershipLost,
    WorkerSupervisor,
    capture_checkpoint,
    checkpoint_ref_for,
    publish_checkpoint,
    restore_checkpoint,
    restore_for_resource,
    validate_checkpoint,
)


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    git(path, "config", "user.name", "test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / ".gitignore").write_text("ignored.data\n", encoding="utf-8")
    (path / "mixed.txt").write_text("base mixed\n", encoding="utf-8")
    (path / "staged.txt").write_text("base staged\n", encoding="utf-8")
    (path / "plain.txt").write_text("base plain\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-m", "base")
    return path


def make_remote_repo(root: Path) -> tuple[Path, Path]:
    remote = root / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    repo = root / "checkout"
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(repo)], check=True, capture_output=True
    )
    git(repo, "checkout", "-b", "main")
    git(repo, "config", "user.name", "test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "base")
    git(repo, "push", "-u", "origin", "main")
    return remote, repo


def make_pr_claim_fixture(root: Path, number: int):
    remote, repo = make_remote_repo(root)
    branch = f"feature/park-{number}"
    git(repo, "checkout", "-b", branch)
    (repo / "file.txt").write_text("PR head\n", encoding="utf-8")
    git(repo, "add", "file.txt")
    git(repo, "commit", "-m", "PR head")
    git(repo, "push", "--set-upstream", "origin", branch)
    head = git(repo, "rev-parse", "HEAD")
    resource = ResourceIdentity("example/project", ResourceKind.PR, number)
    workflow = {
        "parallel_services": {
            "checkpoint": {"allow_untracked": ["new-file.txt"], "exclusions": []}
        }
    }
    policy = {
        "settings": {"repo": {"slug": "example/project"}},
        "workflow": workflow,
    }
    config_version = shared_steps.checkpoint_config_version(policy)
    authority = SharedAuthority(GitPushRefStore(repo), verify_delay_seconds=0)
    authority.acquire(
        resource,
        "host-a",
        "run-a",
        owned_branch_ref=f"refs/heads/{branch}",
    )
    authority.heartbeat(resource, authority.read(resource).record.generation, "run-a", stage="ready")
    info = {
        "number": number,
        "headRefName": branch,
        "headRefOid": head,
        "baseRefName": "main",
        "state": "OPEN",
        "isCrossRepository": False,
        "linkedIssues": [],
    }
    return remote, repo, resource, head, workflow, policy, config_version, authority, info


def make_finish_context(root, repo, authority, resource, policy, info, head, run_id, state):
    workflow = policy["workflow"]
    state_path = Path(root) / "STATE.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    current = authority.read(resource)

    class Supervisor:
        def assert_owned(self):
            if not authority.verify(resource, current.record.generation, run_id):
                raise AssertionError("test owner lost its claim")

        def release(self):
            return None

    owner = SimpleNamespace(
        authority=authority,
        snapshot=current,
        resource=resource,
        generation=current.record.generation,
        run_id=run_id,
        kind="pr",
        number=resource.number,
        supervisor=Supervisor(),
    )

    def set_state(_number, **fields):
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        saved.update(fields)
        state_path.write_text(json.dumps(saved), encoding="utf-8")

    pc = SimpleNamespace(
        DRY=False,
        REPO=resource.repository,
        CHECKOUT=repo,
        CFG=SimpleNamespace(branch="main"),
        WORK=state_path.parent,
        state_path=lambda _number: state_path,
        set_state=set_state,
        shared_active_worker=lambda: (None, None),
        pr_info=lambda _number, fresh=False: dict(info),
        branch_head=lambda value: value["headRefOid"],
        fetch=lambda _info: None,
        log=lambda _message: None,
        scrub=str,
        ledger=lambda **_fields: None,
        set_shared_owner=lambda _owner: None,
    )
    ctx = SimpleNamespace(
        pc=pc,
        pr=resource.number,
        node="ready",
        head=head,
        first_head=head,
        info=info,
        counts=defaultdict(int),
        why=None,
        external_context={},
        shared=SimpleNamespace(
            owner=owner,
            config=policy,
            workflow=workflow,
            publisher_factory=lambda *_args: object(),
            pr=info,
            issue_number=None,
            verified=True,
            authority=authority,
        ),
    )
    return ctx, state_path


def capture(repo: Path, resource: ResourceIdentity, **kwargs):
    return capture_checkpoint(
        repo,
        repository=resource.repository,
        resource=resource,
        generation="generation-1",
        run_id="run-1",
        stage="BUILD",
        config_version="config-3",
        **kwargs,
    )


class FakeAuthority:
    def __init__(self, record=None, response=None, raises=None):
        self.current = SimpleNamespace(record=record) if record is not None else None
        self.response = response
        self.raises = raises
        self.calls = []

    def guarded_update_refs(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.raises:
            raise self.raises
        return self.response

    def read(self, resource):
        return self.current


def record_for(snapshot, ref):
    return SimpleNamespace(
        checkpoint_ref=ref,
        checkpoint_oid=snapshot.commit_oid,
        checkpoint_operation_id=snapshot.operation_id,
    )


class SharedCheckpointTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="shared-checkpoint-test-")
        self.addCleanup(self.tempdir.cleanup)
        self.tmp = Path(self.tempdir.name)
        self.resource = ResourceIdentity("example/project", ResourceKind.ISSUE, 7)

    def test_await_human_finalization_keeps_the_gate_reason(self):
        flow_path = Path(__file__).resolve().parents[1] / "flow.json"
        means = json.loads(flow_path.read_text(encoding="utf-8"))["end_states"]["AWAIT-HUMAN"]["means"]
        long_dependency_reason = (
            "dependency human gate posted at cccccccc (major version bump ("
            + "a" * 180
            + " 1.0.0 -> 2.0.0); comment 779); add the human-approved label or comment"
        )
        self.assertGreater(len(long_dependency_reason), 200)

        cases = (
            (470, "dependency human gate posted at cccccccc (major version bump; comment 777)"),
            (471, "screenshots posted at dddddddd (comment 778); add the human-approved label or comment"),
            (472, long_dependency_reason),
        )
        for number, gate_reason in cases:
            with self.subTest(number=number):
                _remote, repo, resource, head, _workflow, policy, _version, authority, info = (
                    make_pr_claim_fixture(self.tmp / f"await-human-{number}", number)
                )
                state = {
                    "status": "AWAIT-HUMAN",
                    "head": head,
                    "gate_head": head,
                    "why": gate_reason,
                }
                ctx, state_path = make_finish_context(
                    self.tmp / f"await-human-host-{number}",
                    repo,
                    authority,
                    resource,
                    policy,
                    info,
                    head,
                    "run-a",
                    state,
                )
                ctx.why = ""
                closing_comments = []
                logs = []
                ctx.pc.log = logs.append

                def record_visibility(
                    _ctx,
                    _owner,
                    _key,
                    *,
                    stage=None,
                    message=None,
                    _comments=closing_comments,
                    **_kwargs,
                ):
                    if message:
                        _comments.append(message)
                    return True

                with patch.object(
                    shared_steps,
                    "_visibility",
                    record_visibility,
                ):
                    self.assertEqual(
                        shared_steps.finish(
                            ctx,
                            "AWAIT-HUMAN",
                            {"group": "waiting", "means": means},
                        ),
                        "AWAIT-HUMAN",
                        logs,
                    )

                saved = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["why"], gate_reason)
                self.assertEqual(authority.read(resource).record.park_reason, gate_reason)
                run_comments = [
                    message
                    for message in closing_comments
                    if message and message.startswith("shared run ended with AWAIT-HUMAN:")
                ]
                self.assertEqual(len(run_comments), 1)
                self.assertIn(gate_reason, run_comments[0])

        self.assertIn("screenshot", means.lower())
        self.assertIn("dependency update", means.lower())

    def test_resting_finalization_records_and_doubles_same_head_backoff(self):
        _, repo, resource, head, _, policy, config_version, authority, info = make_pr_claim_fixture(
            self.tmp / "rest-remote", 470
        )
        state = {"status": "running", "head": head, "rests": {}, "rest_total": 0, "redesigns": 2}
        ctx, state_path = make_finish_context(
            self.tmp / "rest-host-a", repo, authority, resource, policy, info, head, "run-a", state
        )
        ctx.pc.LIM = {"rest_hours_max": 8}

        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None), patch.object(
            shared_steps.time, "time", return_value=1_000
        ):
            self.assertEqual(
                shared_steps.finish(ctx, "RESTING", {"group": "waiting", "means": "round cap"}),
                "RESTING",
            )

        first = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(first["rests"], {head: 1})
        self.assertEqual(first["rest_total"], 1)
        self.assertEqual(first["rest_until"], 4_600)
        first_checkpoint = shared_checkpoint.read_checkpoint_manifest_for_resource(
            authority, resource, config_version=config_version
        )
        first_saved = first_checkpoint.manifest["workflow_state"]["saved_state"]
        self.assertEqual(first_saved["rest_total"], 1)
        self.assertEqual(first_saved["redesigns"], 2)

        parked = authority.read(resource)
        resumed = authority.acquire(
            resource,
            "host-b",
            "run-b",
            expected_oid=parked.oid,
            wake_condition_satisfied=True,
            owned_branch_ref=f"refs/heads/{info['headRefName']}",
        )
        authority.heartbeat(resource, resumed.record.generation, "run-b", stage="round")
        ctx, state_path = make_finish_context(
            self.tmp / "rest-host-b",
            repo,
            authority,
            resource,
            policy,
            info,
            head,
            "run-b",
            {"status": "RESTING", "head": head},
        )
        ctx.pc.LIM = {"rest_hours_max": 8}
        ctx.shared.restored_state = {"saved_state": first_saved}

        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None), patch.object(
            shared_steps.time, "time", return_value=10_000
        ):
            self.assertEqual(
                shared_steps.finish(ctx, "RESTING", {"group": "waiting", "means": "round cap"}),
                "RESTING",
            )

        second = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(second["rests"], {head: 2})
        self.assertEqual(second["rest_total"], 2)
        self.assertEqual(second["rest_until"], 17_200)
        second_checkpoint = shared_checkpoint.read_checkpoint_manifest_for_resource(
            authority, resource, config_version=config_version
        )
        second_saved = second_checkpoint.manifest["workflow_state"]["saved_state"]
        self.assertEqual(second_saved["redesigns"], 2)

    def test_resting_checkpoint_starts_a_fresh_run_without_losing_pr_counters(self):
        resource = ResourceIdentity("example/project", ResourceKind.PR, 470)
        snapshot = SimpleNamespace(record=SimpleNamespace(resource=resource), oid="parked-oid")
        restored = SimpleNamespace(
            manifest={
                "stage": "round",
                "workflow_state": {
                    "node": "round",
                    "counts": {"rounds": 4, "audits": 2},
                    "saved_state": {
                        "status": "RESTING",
                        "rest_total": 6,
                        "rests": {"head": 6},
                        "rest_until": 123,
                        "redesigns": 2,
                    },
                },
            }
        )
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                DRY=False,
                WORK=self.tmp,
                WT_ROOT=self.tmp / "worktrees",
            ),
            counts=defaultdict(int),
            shared=SimpleNamespace(
                verified=True,
                owner=SimpleNamespace(
                    kind="pr", number=470, authority=object(), resource=resource, snapshot=snapshot
                ),
                workflow={},
                config={},
                restored_state={},
            ),
        )

        with patch.object(shared_steps, "checkpoint_config_version", return_value="config"), patch.object(
            shared_checkpoint, "restore_for_resource", return_value=restored
        ):
            self.assertEqual(shared_steps.shared_pr_restore(ctx, {}), "restored")

        self.assertEqual(dict(ctx.counts), {})
        self.assertEqual(ctx.shared.restored_state["saved_state"]["rest_total"], 6)
        self.assertEqual(ctx.shared.restored_state["saved_state"]["redesigns"], 2)

    def test_checkpoint_preserves_live_index_and_restores_staged_unstaged_and_allowed_untracked(
        self,
    ):
        repo = make_repo(self.tmp / "repo")
        (repo / "mixed.txt").write_text("staged mixed\n", encoding="utf-8")
        git(repo, "add", "mixed.txt")
        (repo / "mixed.txt").write_text("working mixed\n", encoding="utf-8")
        (repo / "staged.txt").write_text("staged only\n", encoding="utf-8")
        git(repo, "add", "staged.txt")
        (repo / "allowed ü.txt").write_text("new untracked\n", encoding="utf-8")
        (repo / "ignored.data").write_text(
            "explicit ignored opt-in\n", encoding="utf-8"
        )
        (repo / ".env.local").write_text(
            "unpublished_private_value\n", encoding="utf-8"
        )
        (repo / "binary.bin").write_bytes(b"\x00\xffbinary\x10data")
        (repo / "safe-link").symlink_to("plain.txt")
        before_head = git(repo, "rev-parse", "HEAD")
        before_index = (repo / ".git" / "index").read_bytes()
        before_status = git(repo, "status", "--porcelain=v1")

        checkpoint = capture(
            repo,
            self.resource,
            allow_untracked=[
                "allowed ü.txt",
                "ignored.data",
                ".env.local",
                "binary.bin",
                "safe-link",
            ],
            workflow_state={"retries": {"BUILD": 2}, "reviewed_heads": ["abc123"]},
        )

        self.assertEqual(git(repo, "rev-parse", "HEAD"), before_head)
        self.assertEqual((repo / ".git" / "index").read_bytes(), before_index)
        self.assertEqual(git(repo, "status", "--porcelain=v1"), before_status)
        self.assertEqual(
            git(repo, "rev-parse", f"{checkpoint.commit_oid}^2^^"), before_head
        )
        valid = validate_checkpoint(
            repo,
            checkpoint.commit_oid,
            repository="example/project",
            resource=self.resource,
            generation="generation-1",
            run_id="run-1",
        )
        self.assertEqual(valid.digest, checkpoint.digest)

        restored = restore_checkpoint(
            repo,
            checkpoint.commit_oid,
            self.tmp / "restored",
            repository="example/project",
            resource=self.resource,
            generation="generation-1",
            run_id="run-1",
        )
        recovered = restored.worktree
        self.assertEqual(
            (recovered / "mixed.txt").read_text(encoding="utf-8"), "working mixed\n"
        )
        self.assertEqual(git(recovered, "show", ":mixed.txt"), "staged mixed")
        self.assertEqual(git(recovered, "show", ":staged.txt"), "staged only")
        self.assertEqual(
            (recovered / "allowed ü.txt").read_text(encoding="utf-8"), "new untracked\n"
        )
        self.assertEqual(
            (recovered / "ignored.data").read_text(encoding="utf-8"),
            "explicit ignored opt-in\n",
        )
        self.assertEqual(
            (recovered / "binary.bin").read_bytes(), b"\x00\xffbinary\x10data"
        )
        self.assertTrue((recovered / "safe-link").is_symlink())
        self.assertEqual((recovered / "safe-link").readlink().as_posix(), "plain.txt")
        self.assertFalse((recovered / ".env.local").exists())
        status = git(recovered, "status", "--porcelain=v1")
        self.assertIn("MM mixed.txt", status)
        self.assertIn("M  staged.txt", status)
        self.assertTrue(
            any(
                line.startswith("?? ") and "allowed" in line
                for line in status.splitlines()
            )
        )
        self.assertNotIn("ignored.data", status)

    def test_restore_accepts_additive_manifest_field(self):
        repo = make_repo(self.tmp / "repo")
        (repo / "plain.txt").write_text("saved work\n", encoding="utf-8")
        canonical_json = shared_checkpoint._canonical_json

        def serialize_with_new_field(value):
            if isinstance(value, dict) and "schema_version" in value:
                value = dict(value)
                value["new_optional_field"] = "manifest extension"
            return canonical_json(value)

        with patch.object(
            shared_checkpoint, "_canonical_json", side_effect=serialize_with_new_field
        ):
            checkpoint = capture(
                repo, self.resource, workflow_state={"saved": True}
            )

        restored = restore_checkpoint(
            repo,
            checkpoint.commit_oid,
            self.tmp / "restored-with-additive-manifest-field",
            repository="example/project",
            resource=self.resource,
            generation="generation-1",
            run_id="run-1",
        )
        self.assertEqual(
            (restored.worktree / "plain.txt").read_text(encoding="utf-8"),
            "saved work\n",
        )
        self.assertEqual(
            restored.manifest["new_optional_field"], "manifest extension"
        )

    def test_staged_private_path_is_removed_from_checkpoint_tree(self):
        repo = make_repo(self.tmp / "repo")
        (repo / ".env").write_text(
            "PRIVATE_TOKEN=never_publish_this_value\n", encoding="utf-8"
        )
        git(repo, "add", ".env")
        checkpoint = capture(repo, self.resource)
        restored = restore_checkpoint(
            repo,
            checkpoint.commit_oid,
            self.tmp / "restored",
            repository="example/project",
            resource=self.resource,
            generation="generation-1",
            run_id="run-1",
        )
        self.assertFalse((restored.worktree / ".env").exists())
        self.assertNotIn(".env", git(restored.worktree, "ls-files"))

    def test_secret_like_content_oversize_file_and_escaping_symlink_are_rejected(self):
        repo = make_repo(self.tmp / "repo")
        (repo / "plain.txt").write_text(
            "github_pat_" + "xY2" * 15 + "\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(CheckpointPolicyError, "secret-like"):
            capture(repo, self.resource)

        git(repo, "checkout", "--", "plain.txt")
        (repo / "plain.txt").write_text("x" * 100, encoding="utf-8")
        with self.assertRaisesRegex(CheckpointPolicyError, "exceeds"):
            capture(repo, self.resource, max_file_bytes=32, max_total_bytes=128)

        git(repo, "checkout", "--", "plain.txt")
        (repo / "escape-link").symlink_to("../../outside")
        with self.assertRaisesRegex(CheckpointPolicyError, "escapes"):
            capture(repo, self.resource, allow_untracked=["escape-link"])

    def test_restore_rejects_wrong_resource_repository_or_generation(self):
        repo = make_repo(self.tmp / "repo")
        (repo / "plain.txt").write_text("changed\n", encoding="utf-8")
        checkpoint = capture(repo, self.resource)
        other_resource = ResourceIdentity("other/repo", ResourceKind.ISSUE, 7)
        with self.assertRaisesRegex(CheckpointIntegrityError, "different repository"):
            validate_checkpoint(
                repo,
                checkpoint.commit_oid,
                repository="other/repo",
                resource=other_resource,
                generation="generation-1",
                run_id="run-1",
            )
        wrong_issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 8)
        with self.assertRaisesRegex(CheckpointIntegrityError, "different issue or PR"):
            validate_checkpoint(
                repo,
                checkpoint.commit_oid,
                repository="example/project",
                resource=wrong_issue,
                generation="generation-1",
                run_id="run-1",
            )
        with self.assertRaisesRegex(CheckpointIntegrityError, "generation"):
            restore_checkpoint(
                repo,
                checkpoint.commit_oid,
                self.tmp / "bad-restore",
                repository="example/project",
                resource=self.resource,
                generation="generation-2",
                run_id="run-1",
            )

    def test_publication_confirms_exact_authority_result_and_reconciles_ambiguous_outcome(
        self,
    ):
        repo = make_repo(self.tmp / "repo")
        (repo / "plain.txt").write_text("changed\n", encoding="utf-8")
        checkpoint = capture(repo, self.resource)
        ref = checkpoint_ref_for(self.resource, "generation-1", "run-1")

        authority = FakeAuthority(
            response=SimpleNamespace(record=record_for(checkpoint, ref))
        )
        result = publish_checkpoint(
            authority,
            self.resource,
            checkpoint,
            checkpoint_ref=ref,
            expected_checkpoint_oid=None,
        )
        self.assertEqual(result.status, "confirmed")
        args, kwargs = authority.calls[0]
        self.assertEqual(args[1:3], ("generation-1", "run-1"))
        self.assertEqual(args[3][ref], (None, checkpoint.commit_oid))
        self.assertEqual(kwargs["checkpoint_oid"], checkpoint.commit_oid)

        ambiguous = FakeAuthority(
            record=record_for(checkpoint, ref), raises=TimeoutError("response lost")
        )
        result = publish_checkpoint(
            ambiguous,
            self.resource,
            checkpoint,
            checkpoint_ref=ref,
            expected_checkpoint_oid=None,
        )
        self.assertEqual(result.status, "confirmed")

        unresolved = FakeAuthority(raises=TimeoutError("response lost"))
        result = publish_checkpoint(
            unresolved,
            self.resource,
            checkpoint,
            checkpoint_ref=ref,
            expected_checkpoint_oid=None,
        )
        self.assertEqual(result.status, "pending")

    def test_checkpoint_refuses_private_file_in_intermediate_unpublished_commit(self):
        _remote, controller = make_remote_repo(self.tmp / "history")
        private = self.tmp / "worker"
        subprocess.run(["git", "clone", "--quiet", "--no-local", str(controller), str(private)], check=True)
        git(private, "config", "user.email", "fixture@example.invalid")
        git(private, "config", "user.name", "fixture")
        # Only a harmless fixture marker is stored under the private filename.
        (private / ".env").write_text("fixture-only\n")
        git(private, "add", ".env")
        git(private, "commit", "-qm", "local scratch")
        git(private, "rm", ".env")
        git(private, "commit", "-qm", "clean scratch")
        authority = SharedAuthority(GitPushRefStore(controller), verify_delay_seconds=0)
        owner = authority.acquire(self.resource, "fixture", "run-1")
        snapshot = capture_checkpoint(private, repository=self.resource.repository, resource=self.resource,
                                      generation=owner.record.generation, run_id="run-1", stage="build",
                                      config_version="v1")
        ref = checkpoint_ref_for(self.resource, owner.record.generation, "run-1")
        with self.assertRaisesRegex(CheckpointPolicyError, "private file path"):
            publish_checkpoint(authority, self.resource, snapshot, checkpoint_ref=ref, expected_checkpoint_oid=None)
        self.assertIsNone(authority.store.read_ref(ref))
        self.assertIsNone(authority.read(self.resource).record.checkpoint_oid)

    def test_changed_prompt_filenames_do_not_prevent_checkpoint_resume(self):
        repo = make_repo(self.tmp / "prompt-change")
        resource = self.resource
        old_prompt = self.tmp / "old-prompt.md"
        new_prompt = self.tmp / "renamed-prompt.md"
        old_prompt.write_text("old instructions\n", encoding="utf-8")
        new_prompt.write_text("current instructions\n", encoding="utf-8")
        manifest = {
            "prompts": {"templates": {"old-prompt": "prompts/old-prompt.md"}},
            "settings": {},
        }
        with patch.object(
            shared_steps.config, "SHARED_PROMPTS", {"old-prompt.md": old_prompt}
        ), patch.object(shared_steps.config.CFG, "field_guide", None):
            saved_version = shared_steps.checkpoint_config_version(manifest)
        (repo / "mixed.txt").write_text("saved work\n", encoding="utf-8")
        checkpoint = capture_checkpoint(
            repo,
            repository=resource.repository,
            resource=resource,
            generation="generation-1",
            run_id="run-1",
            stage="BUILD",
            config_version=saved_version,
        )
        owner = SimpleNamespace(
            snapshot=object(),
            authority=object(),
            resource=resource,
            number=resource.number,
            kind="issue",
        )
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                DRY=False,
                WORK=self.tmp,
                WT_ROOT=self.tmp / "worktrees",
            ),
            shared=SimpleNamespace(
                verified=True,
                owner=owner,
                workflow={},
                config=manifest,
            ),
            counts={},
        )

        def restore_saved_checkpoint(
            _authority, _owner_snapshot, _resource, _destination, *, worktree_root, **_kwargs
        ):
            return restore_checkpoint(
                repo,
                checkpoint.commit_oid,
                Path(worktree_root) / "prompt-change",
                repository=resource.repository,
                resource=resource,
                generation="generation-1",
                run_id="run-1",
            )

        with patch.object(
            shared_steps.config,
            "SHARED_PROMPTS",
            {"renamed-prompt.md": new_prompt},
        ), patch.object(
            shared_checkpoint,
            "restore_for_resource",
            side_effect=restore_saved_checkpoint,
        ):
            current_version = shared_steps.checkpoint_config_version(manifest)
            self.assertNotEqual(current_version, saved_version)
            result = shared_steps._restore(ctx, "issue")

        self.assertEqual(result, "restored", ctx.why if hasattr(ctx, "why") else "")
        self.assertEqual(ctx.shared.restored_stage, "BUILD")
        self.assertEqual(
            (ctx.shared.restored_checkpoint.worktree / "mixed.txt").read_text(
                encoding="utf-8"
            ),
            "saved work\n",
        )

    def test_changed_required_checks_do_not_strand_a_checkpoint(self):
        repo = make_repo(self.tmp / "required-check-change")
        manifest = {"settings": {"accounts": {"checks": ["test (3.11)"]}}}
        config = shared_steps.config
        with patch.object(config, "SHARED_CONFIG", manifest), patch.object(
            config.CFG, "checks", ("test (3.11)",)
        ):
            old_version = shared_steps.checkpoint_config_version(manifest)
            checkpoint = capture_checkpoint(
                repo,
                repository=self.resource.repository,
                resource=self.resource,
                generation="generation-1",
                run_id="run-1",
                stage="BUILD",
                config_version=old_version,
            )
            with patch.object(
                config.CFG, "checks", ("package", "test (3.14)")
            ):
                current_version = shared_steps.checkpoint_config_version(manifest)
                restored = validate_checkpoint(
                    repo,
                    checkpoint.commit_oid,
                    repository=self.resource.repository,
                    resource=self.resource,
                    generation="generation-1",
                    run_id="run-1",
                    config_version=current_version,
                )

        self.assertEqual(restored.manifest["stage"], "BUILD")

    def test_operator_adoption_restores_checkpoint_saved_with_legacy_fingerprint(self):
        repo = make_repo(self.tmp / "legacy-required-check-change")
        resource = self.resource
        old_manifest = {"settings": {"accounts": {"checks": ["test (3.11)"]}}}
        old_version = hashlib.sha256(
            json.dumps(old_manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
        checkpoint = capture_checkpoint(
            repo,
            repository=resource.repository,
            resource=resource,
            generation="generation-1",
            run_id="run-1",
            stage="BUILD",
            config_version=old_version,
        )
        manifest = {"settings": {"accounts": {"checks": ["package", "test (3.14)"]}}}
        current_version = shared_steps.checkpoint_config_version(manifest)
        state_path = self.tmp / "issues" / str(resource.number) / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text(
            json.dumps({"checkpoint_adopted_config_version": current_version}),
            encoding="utf-8",
        )
        ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, WORK=self.tmp, state_path=lambda _number: state_path),
            shared=SimpleNamespace(config=manifest, workflow={}),
        )

        def validate_saved_checkpoint(_authority, _resource, *, config_version=None, **_kwargs):
            return validate_checkpoint(
                repo,
                checkpoint.commit_oid,
                repository=resource.repository,
                resource=resource,
                generation="generation-1",
                run_id="run-1",
                config_version=config_version,
            )

        with patch.object(shared_steps, "_authority", return_value=object()), patch.object(
            shared_checkpoint,
            "read_checkpoint_manifest_for_resource",
            side_effect=validate_saved_checkpoint,
        ):
            restored = shared_steps._read_remote_checkpoint(ctx, resource)

        self.assertEqual(restored.manifest["stage"], "BUILD")

    def test_adopted_legacy_checkpoint_restores_through_worker_path(self):
        repo = make_repo(self.tmp / "legacy-worker-restore")
        resource = self.resource
        old_manifest = {"settings": {"accounts": {"checks": ["test (3.11)"]}}}
        old_version = hashlib.sha256(
            json.dumps(old_manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
        checkpoint = capture_checkpoint(
            repo,
            repository=resource.repository,
            resource=resource,
            generation="generation-1",
            run_id="run-1",
            stage="BUILD",
            config_version=old_version,
        )
        manifest = {"settings": {"accounts": {"checks": ["package", "test (3.14)"]}}}
        current_version = shared_steps.checkpoint_config_version(manifest)
        state_path = self.tmp / "issues" / str(resource.number) / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text(
            json.dumps({"checkpoint_adopted_config_version": current_version}),
            encoding="utf-8",
        )
        owner = SimpleNamespace(
            snapshot=object(),
            authority=object(),
            resource=resource,
            number=resource.number,
            kind="issue",
        )
        ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, WORK=self.tmp, WT_ROOT=self.tmp / "worktrees"),
            shared=SimpleNamespace(
                verified=True,
                owner=owner,
                workflow={},
                config=manifest,
            ),
            counts={},
        )

        def validate_saved_checkpoint(_authority, _snapshot, _resource, _destination,
                                      *, config_version=None, **_kwargs):
            return validate_checkpoint(
                repo,
                checkpoint.commit_oid,
                repository=resource.repository,
                resource=resource,
                generation="generation-1",
                run_id="run-1",
                config_version=config_version,
            )

        with patch.object(
            shared_checkpoint,
            "restore_for_resource",
            side_effect=validate_saved_checkpoint,
        ):
            result = shared_steps._restore(ctx, "issue")

        self.assertEqual(result, "restored", ctx.why if hasattr(ctx, "why") else "")
        self.assertEqual(ctx.shared.restored_stage, "BUILD")

    def test_real_authority_publishes_checkpoint_and_another_clone_restores_it(self):
        remote, repo = make_remote_repo(self.tmp / "remote-case")
        resource = ResourceIdentity("example/project", ResourceKind.ISSUE, 11)
        clock = [0.0]
        authority = SharedAuthority(
            GitPushRefStore(repo),
            verify_delay_seconds=0,
            heartbeat_interval_seconds=10,
            missed_heartbeat_count=3,
            monotonic=lambda: clock[0],
            utc_ms_clock=lambda: 123456,
        )
        owner = authority.acquire(resource, "env-one", "run-remote")
        # The stage worker and the credentialed controller have separate object databases.
        private = self.tmp / "private-worker"
        subprocess.run(["git", "clone", "--quiet", "--no-local", str(repo), str(private)], check=True)
        (private / "file.txt").write_text("staged change\n", encoding="utf-8")
        git(private, "add", "file.txt")
        (private / "file.txt").write_text("working change\n", encoding="utf-8")
        first_checkpoint = capture_checkpoint(
            private,
            repository=resource.repository,
            resource=resource,
            generation=owner.record.generation,
            run_id=owner.record.run_id,
            stage="BUILD",
            config_version="config-v1",
        )
        first_ref = checkpoint_ref_for(
            resource, owner.record.generation, owner.record.run_id
        )
        first_result = publish_checkpoint(
            authority,
            resource,
            first_checkpoint,
            checkpoint_ref=first_ref,
            expected_checkpoint_oid=None,
        )
        self.assertEqual(first_result.status, "confirmed", first_result.detail)

        def take_over(run_id):
            observation = authority.observe_staleness(resource)
            for _ in range(3):
                clock[0] += 10
                observation = authority.observe_staleness(resource)
            return authority.takeover(resource, observation, "env-recovery", run_id)

        owner_two = take_over("run-current")
        self.assertEqual(owner_two.record.checkpoint_oid, first_checkpoint.commit_oid)
        (private / "file.txt").write_text("stale divergent edit\n", encoding="utf-8")
        stale_snapshot = capture_checkpoint(
            private,
            repository=resource.repository,
            resource=resource,
            generation=owner.record.generation,
            run_id=owner.record.run_id,
            stage="BUILD",
            config_version="config-v1",
        )
        stale = publish_checkpoint(
            authority,
            resource,
            stale_snapshot,
            checkpoint_ref=first_ref,
            expected_checkpoint_oid=first_checkpoint.commit_oid,
        )
        self.assertEqual(stale.status, "rejected")
        (private / "file.txt").write_text("working change\n", encoding="utf-8")

        snapshot = capture_checkpoint(
            private,
            repository=resource.repository,
            resource=resource,
            generation=owner_two.record.generation,
            run_id=owner_two.record.run_id,
            stage="BUILD",
            config_version="config-v1",
        )
        ref = checkpoint_ref_for(
            resource, owner_two.record.generation, owner_two.record.run_id
        )
        result = publish_checkpoint(
            authority,
            resource,
            snapshot,
            checkpoint_ref=ref,
            expected_checkpoint_oid=None,
        )
        self.assertEqual(result.status, "confirmed", result.detail)
        confirmed = authority.read(resource)
        self.assertEqual(confirmed.record.checkpoint_ref, ref)
        self.assertEqual(confirmed.record.checkpoint_oid, snapshot.commit_oid)
        self.assertEqual(
            confirmed.record.checkpoint_operation_id, snapshot.operation_id
        )
        owner_three = take_over("run-latest")
        self.assertEqual(owner_three.record.checkpoint_oid, snapshot.commit_oid)

        other_repo = self.tmp / "other-checkout"
        subprocess.run(
            ["git", "clone", "-q", str(remote), str(other_repo)],
            check=True,
            capture_output=True,
        )
        other_authority = SharedAuthority(
            GitPushRefStore(other_repo),
            verify_delay_seconds=0,
            heartbeat_interval_seconds=10,
            missed_heartbeat_count=3,
            monotonic=lambda: clock[0],
            utc_ms_clock=lambda: 123456,
        )
        other_owner = other_authority.read(resource)
        self.assertEqual(other_owner.record.generation, owner_three.record.generation)
        restored = restore_for_resource(
            other_authority,
            other_owner,
            resource,
            self.tmp / "work" / "issues" / "11",
            worktree_root=self.tmp / "worktrees",
            config_version="config-v1",
        )
        self.assertIsNotNone(restored)
        self.assertEqual(
            (restored.worktree / "file.txt").read_text(encoding="utf-8"),
            "working change\n",
        )
        self.assertEqual(git(restored.worktree, "show", ":file.txt"), "staged change")

    def test_supervisor_runs_independent_timers_and_stops_after_lost_ownership(self):
        now = [0.0]
        heartbeats = []
        checkpoints = []
        heartbeat_result = [True]
        supervisor = WorkerSupervisor(
            heartbeat=lambda: (heartbeats.append(now[0]), heartbeat_result[0])[1],
            checkpoint=lambda: checkpoints.append(now[0]),
            heartbeat_interval=10,
            checkpoint_interval=6,
            heartbeat_retry_interval=2,
            clock=lambda: now[0],
        ).start(background=False)
        supervisor.assert_owned()
        self.assertEqual(heartbeats, [0.0])
        self.assertEqual(checkpoints, [0.0])

        now[0] = 6
        supervisor.tick()
        self.assertEqual(checkpoints, [0.0, 6])
        self.assertEqual(heartbeats, [0.0])

        now[0] = 10
        supervisor.tick()
        self.assertEqual(heartbeats, [0.0, 10])
        self.assertEqual(checkpoints, [0.0, 6])

        heartbeat_result[0] = False
        now[0] = 20
        supervisor.tick()
        self.assertTrue(supervisor.stopped)
        self.assertTrue(supervisor.ownership_lost)
        with self.assertRaises(OwnershipLost):
            supervisor.assert_owned()
        now[0] = 100
        supervisor.tick()
        self.assertEqual(heartbeats, [0.0, 10, 20])

    def test_heartbeat_timeout_suspends_work_and_retries_before_checkpoint(self):
        now = [0.0]
        calls = []

        def heartbeat():
            calls.append("heartbeat")
            if len(calls) == 1:
                raise TimeoutError("ambiguous heartbeat")
            return True

        supervisor = WorkerSupervisor(
            heartbeat=heartbeat,
            checkpoint=lambda: calls.append("checkpoint"),
            heartbeat_interval=20,
            checkpoint_interval=20,
            heartbeat_retry_interval=3,
            clock=lambda: now[0],
        ).start(background=False)
        self.assertFalse(supervisor.ownership_verified)
        self.assertEqual(calls, ["heartbeat"])
        with self.assertRaises(OwnershipLost):
            supervisor.assert_owned()
        now[0] = 3
        supervisor.tick()
        self.assertTrue(supervisor.ownership_verified)
        self.assertEqual(calls, ["heartbeat", "heartbeat", "checkpoint"])
        supervisor.release()
        self.assertTrue(supervisor.stopped)

    def test_normal_park_after_worker_exit_restores_pinned_dirty_state_on_another_host(self):
        remote, repo, resource, head, _workflow, policy, config_version, authority, info = make_pr_claim_fixture(
            self.tmp / "remote-fixture", 7
        )
        generation = authority.read(resource).record.generation

        prior_worktree = self.tmp / "prior-worker"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "--quiet", "--detach", str(prior_worktree), head],
            check=True,
            capture_output=True,
        )
        (prior_worktree / "file.txt").write_text("staged worker edit\n", encoding="utf-8")
        git(prior_worktree, "add", "file.txt")
        (prior_worktree / "file.txt").write_text("unstaged worker edit\n", encoding="utf-8")
        (prior_worktree / "new-file.txt").write_text("allowlisted worker file\n", encoding="utf-8")
        prior = capture_checkpoint(
            prior_worktree,
            repository="example/project",
            resource=resource,
            generation=generation,
            run_id="run-a",
            stage="review",
            config_version=config_version,
            workflow_state={
                "node": "review",
                "head": head,
                "saved_state": {
                    "status": "READY",
                    "head": head,
                    "gate_head": head,
                    "screenshot_head": head,
                    "screenshot_evidence_sha256": "a" * 64,
                    "screenshot_verdict": "approved",
                },
            },
            allow_untracked=["new-file.txt"],
            operation_id="prior-worker-checkpoint",
        )
        ref = checkpoint_ref_for(resource, generation, "run-a")
        self.assertEqual(
            publish_checkpoint(
                authority,
                resource,
                prior,
                checkpoint_ref=ref,
                expected_checkpoint_oid=None,
            ).status,
            "confirmed",
        )
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(prior_worktree)],
            check=True,
            capture_output=True,
        )

        # The current run cleared an earlier screenshot approval. Final capture
        # must preserve current evidence without reviving the cleared approval.
        ctx, _state_path = make_finish_context(
            self.tmp / "host-a",
            repo,
            authority,
            resource,
            policy,
            info,
            head,
            "run-a",
            {"status": "READY", "head": head, "gate_head": head, "reviewed_head": head},
        )
        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
            self.assertEqual(
                shared_steps.finish(ctx, "READY", {"group": "waiting", "means": "ready"}),
                "READY",
            )

        parked = authority.read(resource)
        self.assertEqual(parked.record.lifecycle.value, "waiting")
        final = shared_checkpoint.read_checkpoint_manifest_for_resource(
            authority, resource, config_version=config_version
        )
        state = final.manifest["workflow_state"]
        self.assertEqual(final.manifest["base_oid"], head)
        self.assertEqual(git(repo, "worktree", "list", "--porcelain").count("worktree "), 1)
        self.assertEqual(state["saved_state"]["status"], "READY")
        self.assertEqual(state["saved_state"]["gate_head"], head)
        self.assertNotIn("screenshot_evidence_sha256", state["saved_state"])

        host_b = self.tmp / "host-b-checkout"
        subprocess.run(
            ["git", "clone", "--quiet", str(remote), str(host_b)],
            check=True,
            capture_output=True,
        )
        authority_b = SharedAuthority(GitPushRefStore(host_b), verify_delay_seconds=0)
        resumed = authority_b.acquire(
            resource,
            "host-b",
            "run-b",
            expected_oid=parked.oid,
            wake_condition_satisfied=True,
            owned_branch_ref=f"refs/heads/{info['headRefName']}",
        )
        working = authority_b.heartbeat(
            resource, resumed.record.generation, "run-b", stage="resume"
        )
        restored = restore_for_resource(
            authority_b,
            working,
            resource,
            self.tmp / "host-b-state",
            worktree_root=self.tmp / "host-b-worktrees",
            config_version=config_version,
            exclusions=(),
        )
        self.assertIsNotNone(restored)
        self.assertEqual(git(restored.worktree, "rev-parse", "HEAD"), head)
        self.assertEqual((restored.worktree / "file.txt").read_text(encoding="utf-8"), "unstaged worker edit\n")
        self.assertEqual(git(restored.worktree, "show", ":file.txt"), "staged worker edit")
        self.assertEqual((restored.worktree / "new-file.txt").read_text(encoding="utf-8"), "allowlisted worker file\n")
        self.assertEqual(restored.manifest["workflow_state"]["saved_state"]["gate_head"], head)

    def test_no_prior_checkpoint_parks_no_verdict_at_clean_head_and_restores_on_another_host(self):
        remote, repo, resource, head, _workflow, policy, config_version, authority, info = make_pr_claim_fixture(
            self.tmp / "clean-remote", 8
        )
        ctx, _state_path = make_finish_context(
            self.tmp / "clean-host-a",
            repo,
            authority,
            resource,
            policy,
            info,
            head,
            "run-a",
            {"status": "NO-VERDICT", "head": head},
        )
        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
            self.assertEqual(
                shared_steps.finish(ctx, "NO-VERDICT", {"group": "waiting", "means": "review needs retry"}),
                "NO-VERDICT",
            )

        parked = authority.read(resource)
        self.assertEqual(parked.record.lifecycle.value, "waiting")
        remote_checkpoint = shared_checkpoint.read_checkpoint_manifest_for_resource(
            authority, resource, config_version=config_version
        )
        self.assertEqual(remote_checkpoint.manifest["base_oid"], head)
        self.assertEqual(remote_checkpoint.manifest["workflow_state"]["saved_state"]["status"], "NO-VERDICT")
        self.assertEqual(
            git(repo, "worktree", "list", "--porcelain").count("worktree "), 1,
            "final temporary worktree remained registered",
        )

        host_b = self.tmp / "clean-host-b-checkout"
        subprocess.run(["git", "clone", "--quiet", str(remote), str(host_b)], check=True, capture_output=True)
        authority_b = SharedAuthority(GitPushRefStore(host_b), verify_delay_seconds=0)
        resumed = authority_b.acquire(
            resource,
            "host-b",
            "run-b",
            expected_oid=parked.oid,
            wake_condition_satisfied=True,
            owned_branch_ref=f"refs/heads/{info['headRefName']}",
        )
        working = authority_b.heartbeat(resource, resumed.record.generation, "run-b", stage="resume")
        restored = restore_for_resource(
            authority_b,
            working,
            resource,
            self.tmp / "clean-host-b-state",
            worktree_root=self.tmp / "clean-host-b-worktrees",
            config_version=config_version,
            exclusions=(),
        )
        self.assertIsNotNone(restored)
        self.assertEqual(git(restored.worktree, "rev-parse", "HEAD"), head)
        self.assertEqual(git(restored.worktree, "status", "--porcelain"), "")

    def test_final_review_park_rejects_head_movement_after_ci_read(self):
        import chain_steps

        _, repo, resource, head, _, policy, _, authority, info = make_pr_claim_fixture(
            self.tmp / "review-ci-remote", 9
        )
        ctx, _ = make_finish_context(
            self.tmp / "review-ci-host", repo, authority, resource, policy, info, head, "run-a", {"head": head}
        )
        ctx.node, ctx.st0, ctx.prev_key = "ci_pending", {}, None
        ctx.pc.time = SimpleNamespace(time=lambda: 123.0)

        def pending(_number, checked_head):
            self.assertEqual(checked_head, head)
            git(repo, "commit", "--allow-empty", "-m", "Move PR during status read")
            git(repo, "push", "origin", info["headRefName"])
            info["headRefOid"] = git(repo, "rev-parse", "HEAD")
            return True

        ctx.pc.ci_pending = pending
        self.assertEqual(chain_steps.ci_pending_review(ctx, {}), "pending")
        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
            self.assertEqual(
                shared_steps.finish(ctx, "WAITING-CI", {"group": "waiting", "means": "pending checks"}),
                "RECOVERY-RETRY",
            )

        current = authority.read(resource)
        self.assertEqual(current.record.lifecycle.value, "released")  # not parked, and no place is held (#763)
        self.assertIsNone(current.record.checkpoint_oid)

    def test_final_park_survives_a_configuration_change(self):
        _remote, repo, resource, head, _workflow, policy, _config_version, authority, info = make_pr_claim_fixture(
            self.tmp / "config-mismatch-remote", 440
        )
        ctx, _unused_path = make_finish_context(
            self.tmp / "config-mismatch-host",
            repo,
            authority,
            resource,
            policy,
            info,
            head,
            "run-a",
            {"status": "WAITING-CI", "head": head, "why": "waiting for CI checks"},
        )
        state_path = self.tmp / "config-mismatch-host" / "prs" / str(resource.number) / "STATE.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps({"status": "WAITING-CI", "head": head, "why": "waiting for CI checks"}),
            encoding="utf-8",
        )
        ctx.pc.WORK = self.tmp / "config-mismatch-host"
        ctx.pc.state_path = lambda _number: state_path

        def set_state(_number, **fields):
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            saved.update(fields)
            state_path.write_text(json.dumps(saved), encoding="utf-8")

        ctx.pc.set_state = set_state
        ctx.why = "waiting for CI checks"
        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
            checkpoint = shared_steps._publish_checkpoint_from_worktree(
                ctx, ctx.shared.owner, repo, pinned_head=head
            )
            self.assertEqual(checkpoint.status, "confirmed")
            policy["workflow"]["parallel_services"]["checkpoint"]["max_file_bytes"] = 16 * 1024 * 1024
            self.assertEqual(
                shared_steps.finish(
                    ctx,
                    "WAITING-CI",
                    {"group": "waiting", "means": "waiting for CI checks"},
                ),
                "WAITING-CI",
            )

        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "WAITING-CI")
        self.assertNotIn("checkpoint configuration version does not match", saved["why"])

    def test_final_park_rejects_pr_head_movement_during_capture_without_worktree_leak(self):
        _remote, repo, resource, head, _workflow, policy, _config_version, authority, info = make_pr_claim_fixture(
            self.tmp / "moving-remote", 9
        )
        ctx, _state_path = make_finish_context(
            self.tmp / "moving-host-a",
            repo,
            authority,
            resource,
            policy,
            info,
            head,
            "run-a",
            {"status": "NO-VERDICT", "head": head},
        )
        (repo / "file.txt").write_text("moved PR head\n", encoding="utf-8")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", "move PR head")
        git(repo, "push", "origin", info["headRefName"])
        moved = {**info, "headRefOid": git(repo, "rev-parse", "HEAD")}
        reads = [0]

        def pr_info(_number, fresh=False):
            reads[0] += 1
            return dict(info if reads[0] == 1 else moved)

        logs = []
        ctx.pc.pr_info = pr_info
        ctx.pc.log = logs.append
        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
            self.assertEqual(
                shared_steps.finish(ctx, "NO-VERDICT", {"group": "waiting", "means": "review needs retry"}),
                "RECOVERY-RETRY",
            )

        current = authority.read(resource)
        self.assertEqual(current.record.lifecycle.value, "released")  # not parked, and no place is held (#763)
        self.assertIsNone(current.record.checkpoint_oid)
        self.assertTrue(any("PR head changed" in message for message in logs), logs)
        self.assertEqual(
            git(repo, "worktree", "list", "--porcelain").count("worktree "), 1,
            "failed final capture left a temporary worktree registered",
        )

    def test_waiting_ci_park_discards_dirty_checkpoint_from_replaced_head(self):
        remote, repo, resource, head, _workflow, policy, config_version, authority, info = (
            make_pr_claim_fixture(self.tmp / "replaced-head-remote", 10)
        )
        generation = authority.read(resource).record.generation
        prior_worktree = self.tmp / "review-worker"
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "--quiet", "--detach", str(prior_worktree), head],
            check=True,
            capture_output=True,
        )
        (prior_worktree / "new-file.txt").write_text("review probe\n", encoding="utf-8")
        prior = capture_checkpoint(
            prior_worktree,
            repository="example/project",
            resource=resource,
            generation=generation,
            run_id="run-a",
            stage="review",
            config_version=config_version,
            workflow_state={"node": "review", "head": head, "saved_state": {"status": "READY"}},
            allow_untracked=["new-file.txt"],
            operation_id="review-checkpoint-before-fix",
        )
        ref = checkpoint_ref_for(resource, generation, "run-a")
        self.assertEqual(
            publish_checkpoint(
                authority,
                resource,
                prior,
                checkpoint_ref=ref,
                expected_checkpoint_oid=None,
            ).status,
            "confirmed",
        )
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(prior_worktree)],
            check=True,
            capture_output=True,
        )

        (repo / "file.txt").write_text("fixed PR head\n", encoding="utf-8")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-m", "fix PR head")
        git(repo, "push", "origin", info["headRefName"])
        new_head = git(repo, "rev-parse", "HEAD")
        info["headRefOid"] = new_head
        ctx, _state_path = make_finish_context(
            self.tmp / "host-a",
            repo,
            authority,
            resource,
            policy,
            info,
            new_head,
            "run-a",
            {"status": "WAITING-CI", "head": new_head, "ci_wait": "review", "ci_settled": False},
        )
        ctx.node = "ci_pending"

        with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
            self.assertEqual(
                shared_steps.finish(
                    ctx,
                    "WAITING-CI",
                    {"group": "waiting", "means": "pending checks"},
                ),
                "WAITING-CI",
            )

        parked = authority.read(resource)
        self.assertEqual(parked.record.lifecycle.value, "waiting")
        self.assertEqual(parked.record.wake_condition, "status:WAITING-CI")
        final = shared_checkpoint.read_checkpoint_manifest_for_resource(
            authority, resource, config_version=config_version
        )
        self.assertEqual(final.manifest["base_oid"], new_head)
        self.assertEqual(final.manifest["workflow_state"]["saved_state"]["ci_wait"], "review")

        host_b = self.tmp / "host-b-checkout"
        subprocess.run(
            ["git", "clone", "--quiet", str(remote), str(host_b)],
            check=True,
            capture_output=True,
        )
        authority_b = SharedAuthority(GitPushRefStore(host_b), verify_delay_seconds=0)
        resumed = authority_b.acquire(
            resource,
            "host-b",
            "run-b",
            expected_oid=parked.oid,
            wake_condition_satisfied=True,
            owned_branch_ref=f"refs/heads/{info['headRefName']}",
        )
        self.assertEqual(resumed.record.lifecycle.value, "claimed")
        self.assertEqual(resumed.record.run_id, "run-b")


if __name__ == "__main__":
    unittest.main()
