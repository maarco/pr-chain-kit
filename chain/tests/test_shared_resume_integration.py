"""Two-controller crash/takeover test through the shared chain engine.

Run directly with ``python3 -B chain/tests/test_shared_resume_integration.py``.
The test uses a disposable bare remote and two controller clones; no GitHub or
pytest dependency is needed.
"""

from __future__ import annotations
import fixture_config  # noqa: E402,I001

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(fixture_config.path())
TEST_FILE = Path(__file__).resolve()
REPO_SLUG = "example-org/example-repo"
ISSUE = 7
PR = 99
HEAD = "0123456789abcdef0123456789abcdef01234567"


def run(*command: str | Path, cwd: Path | None = None, env=None) -> str:
    result = subprocess.run(
        list(map(str, command)),
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def git(path: Path, *args: str) -> str:
    return run("git", "-C", path, *args)


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    whole = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # a reader waits only for the name, so it must never see half a file
    whole.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
    whole.replace(path)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def wait_for(path: Path, process: subprocess.Popen, timeout: float = 120) -> None:
    # The limit only tells a hang from a slow host: a controller that exits early fails at once below (#504).
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        code = process.poll()
        if code is not None:
            stdout, stderr = process.communicate()
            raise AssertionError(
                f"controller exited before checkpoint marker ({code})\n"
                f"stdout:\n{stdout}\nstderr:\n{stderr}"
            )
        time.sleep(0.05)
    process.kill()
    stdout, stderr = process.communicate()
    raise AssertionError(
        f"controller did not reach its checkpoint marker\nstdout:\n{stdout}\nstderr:\n{stderr}"
    )


def build_fixture(root: Path) -> tuple[Path, Path, Path]:
    remote = root / "remote.git"
    seed = root / "seed"
    clone_a = root / "controller-a"
    clone_b = root / "controller-b"
    run("git", "init", "--quiet", "--bare", "--initial-branch=main", remote)
    run("git", "init", "--quiet", "-b", "main", seed)
    git(seed, "config", "user.name", "integration test")
    git(seed, "config", "user.email", "test@example.invalid")
    (seed / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(seed, "add", "tracked.txt")
    git(seed, "commit", "--quiet", "-m", "base")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "--quiet", "--set-upstream", "origin", "main")
    run(
        "git",
        "--git-dir",
        remote,
        "symbolic-ref",
        "HEAD",
        "refs/heads/main",
    )
    for clone in (clone_a, clone_b):
        run("git", "clone", "--quiet", remote, clone)
        git(clone, "config", "user.name", "integration test")
        git(clone, "config", "user.email", "test@example.invalid")
    return remote, clone_a, clone_b


def child_environment(clone: Path, controller_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PR_CHAIN_CONFIG": str(CONFIG),
            "KIT_REPO": REPO_SLUG,
            "KIT_CHECKOUT": str(clone),
            "KIT_WORK": str(controller_dir / "work"),
            "PR_CHAIN_WT_ROOT": str(controller_dir / "worktrees"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


def child(mode: str, root: Path, clone: Path, controller_dir: Path) -> None:
    """Run one real chain_engine graph in an isolated controller process."""
    sys.path.insert(0, str(ROOT / "chain"))
    import importlib.machinery
    import importlib.util
    from types import SimpleNamespace

    loader = importlib.machinery.SourceFileLoader(
        "prchain_shared_test", str(ROOT / "bin" / "pr-chain")
    )
    spec = importlib.util.spec_from_loader("prchain_shared_test", loader)
    pc = importlib.util.module_from_spec(spec)
    loader.exec_module(pc)

    import chain_engine
    import chain_steps
    import config
    import shared_authority
    import shared_steps

    config.SHARED_CONFIG = {
        "github": {},
        "settings": {
            "repo": {"slug": REPO_SLUG, "checkout": str(clone), "python": str(controller_dir / "bin/python")},
            "paths": {"work": str(controller_dir), "worktree_root": str(controller_dir / "worktrees")},
        },
        "workflow": {
            "parallel_services": {
                "heartbeat": {"interval_seconds": 60, "missed_before_stale": 3},
                "checkpoint": {
                    "interval_seconds": 61,
                    "allow_untracked": ["new-file.txt"],
                    "exclusions": [],
                    "max_file_bytes": 8 * 1024 * 1024,
                    "max_total_bytes": 64 * 1024 * 1024,
                },
            },
            "ownership_verification": {"wait_seconds": 0},
            "nodes": {},
            "end_states": {},
        },
    }
    config.SHARED_PATHS = {}

    database = root / "remote-state.json"
    if not database.exists():
        write_json(
            database,
            {
                "issue": {
                    "number": ISSUE,
                    "title": "recover interrupted work",
                    "body": "Keep the existing draft PR and resume its work.",
                    "state": "OPEN",
                    "labels": [{"name": "bug"}],
                },
                "prs": [],
                "draft_creations": [],
            },
        )

    fake_time = [0.0]
    authority = shared_authority.SharedAuthority(
        shared_authority.GitPushRefStore(clone),
        heartbeat_interval_seconds=1,
        missed_heartbeat_count=3,
        verify_delay_seconds=0,
        monotonic=lambda: fake_time[0],
        utc_ms_clock=lambda: 1_800_000_000_000,
        sleeper=lambda _seconds: None,
        max_observation_gap_seconds=1,
        observer_id=mode,
    )

    def issue_json(*_args):
        return read_json(database)["issue"]

    def pr_row(number=PR):
        rows = read_json(database)["prs"]
        return next((row for row in rows if row["number"] == number), None)

    def pr_info(number, *, fresh=False):
        row = pr_row(number)
        if row is None:
            raise AssertionError(f"fake GitHub has no PR #{number}")
        return {
            **row,
            "state": "OPEN",
            "author": {"login": "owner"},
            "headRefOid": row["headRefOid"],
            "baseRefName": "main",
            "isCrossRepository": False,
            "files": [],
            "linkedIssues": [{"number": ISSUE}],
        }

    class FakeGitHub:
        def issue(self, _number, **_kwargs):
            return issue_json()

        def issue_dependency_counts(self, **_kwargs):
            return {ISSUE: 0}

        def prs(self, **_kwargs):
            return read_json(database)["prs"]

    pc.DRY = False
    pc.REPO = REPO_SLUG
    pc.CHECKOUT = clone
    pc.WORK = controller_dir / "work"
    pc.WT_ROOT = controller_dir / "worktrees"
    pc.WORK.mkdir(parents=True, exist_ok=True)
    pc.WT_ROOT.mkdir(parents=True, exist_ok=True)
    pc.STOPFILE = pc.WORK / "STOP"
    pc.NO_BUILD = pc.WORK / "NO-BUILD"
    pc.CFG = SimpleNamespace(branch="main")
    # This transport fixture runs instrumented local stages in place of provider processes.
    pc.shared_validate_runner = lambda: None
    pc.OUR_AUTHORS = {"owner"}
    pc.BLOCK_LABELS = set()
    pc.DRY = False
    pc.LIM = {"max_steps": 100}
    pc._set_shared_active_worker(None, None)
    pc.log = print
    pc.issue_set = lambda *_args, **_kwargs: None
    pc.issue_end = lambda *_args, **_kwargs: None
    pc.state_path = lambda number: pc.WORK / "prs" / str(number) / "STATE.json"
    pc.gh_json = lambda *args, **_kwargs: pr_info(int(args[2])) if args[:2] == ("pr", "view") else issue_json()
    pc.gh_client = lambda: FakeGitHub()
    pc.pr_info = pr_info
    pc.branch_head = lambda info: info["headRefOid"]
    pc.is_our_author = lambda author: author == "owner"
    pc.exclusion = lambda *_args: None
    pc.set_shared_operation_scope = lambda _scope: None
    pc.current_shared_owner = lambda: None

    # Keep the real worker supervisor / authority heartbeat active; fake only the
    # GitHub visibility projection, which is intentionally outside this local test.
    shared_steps._visibility = lambda *_args, **_kwargs: None

    issue_resource = shared_authority.ResourceIdentity(
        REPO_SLUG, shared_authority.ResourceKind.ISSUE, ISSUE
    )
    pr_resource = shared_authority.ResourceIdentity(
        REPO_SLUG, shared_authority.ResourceKind.PR, PR
    )
    pc.RESUME_OWNED = (
        "AWAIT-HUMAN",
        "WAITING-CI",
        "LAND-STOPPED",
        "READY",
        "BATCH-READY",
    )
    pc.pr_state_files = lambda: sorted((pc.WORK / "prs").glob("*/STATE.json"))

    def set_state(number, **fields):
        path = pc.state_path(number)
        state = read_json(path, {})
        state.update(fields)
        write_json(path, state)

    def ledger(*_args, **fields):
        if mode != "takeover" or fields.get("stage") != "shared-end":
            return
        parked = authority.read(pr_resource)
        if parked is None:
            raise AssertionError("PR claim disappeared during parking")
        lifecycle = getattr(parked.record.lifecycle, "value", parked.record.lifecycle)
        if lifecycle != "waiting":
            raise AssertionError("READY run did not persist a remote parked claim")
        write_json(
            root / "controller-b-ready.json",
            {
                "checkpoint_oid": parked.record.checkpoint_oid,
                "checkpoint_ref": parked.record.checkpoint_ref,
                "generation": parked.record.generation,
                "wake_condition": parked.record.wake_condition,
            },
        )
        while True:
            time.sleep(10)

    pc.set_state = set_state
    pc.ledger = ledger
    run_ids = {
        "first": "controller-a-run-1",
        "takeover": "controller-b-run-1",
        "resume": "controller-a-run-2",
    }
    environment_ids = {
        "first": "controller-a",
        "takeover": "controller-b",
        "resume": "controller-a",
    }
    args = SimpleNamespace()

    def capture_and_publish(ctx, _stage, active_worktree):
        owner = ctx.shared.owner
        pc._set_shared_active_worker(active_worktree, None)
        result = owner.supervisor.checkpoint_now()
        if result.status != "confirmed":
            raise AssertionError(f"checkpoint was not confirmed: {result}")
        latest = owner.authority.read(owner.resource)
        if latest.record.checkpoint_oid != result.checkpoint_oid:
            raise AssertionError(
                "authoritative checkpoint pointer does not match artifact"
            )
        owner.snapshot = latest
        return result

    if mode == "first":
        active = clone / "capture-issue"
        run(
            "git", "-C", clone, "worktree", "add", "--quiet", "--detach", active, "HEAD"
        )
        (active / "tracked.txt").write_text("staged issue edit\n", encoding="utf-8")
        git(active, "add", "tracked.txt")
        (active / "tracked.txt").write_text("unstaged issue edit\n", encoding="utf-8")
        (active / "new-file.txt").write_text("allowlisted work\n", encoding="utf-8")
        (pc.WORK / "issues" / str(ISSUE)).mkdir(parents=True, exist_ok=True)
        write_json(
            pc.WORK / "issues" / str(ISSUE) / "STATE.json",
            {"status": "BUILDING", "branch": "fix/issue-7", "retries": {"build": 1}},
        )
        flow = {
            "start": "claim",
            "nodes": {
                "claim": {"do": "shared_claim", "next": {"issue_acquired": "verify"}},
                "verify": {
                    "do": "shared_issue_verify",
                    "next": {"verified": "restore"},
                },
                "restore": {
                    "do": "shared_restore",
                    "next": {"none": "reconcile", "restored": "reconcile"},
                },
                "reconcile": {
                    "do": "shared_reconcile",
                    "next": {"issue_without_pr": "checkpoint"},
                },
                "checkpoint": {
                    "do": "test_issue_checkpoint",
                    "count": "issue_attempts",
                    "next": {},
                },
            },
            "end_states": {},
            "limits": {},
        }

        def issue_checkpoint(ctx, _args):
            pc._set_shared_active_worker(active, None)
            capture_and_publish(ctx, "checkpoint", active)
            write_json(
                root / "controller-a-ready.json",
                {
                    "checkpoint_ref": ctx.shared.owner.snapshot.record.checkpoint_ref,
                    "checkpoint_oid": ctx.shared.owner.snapshot.record.checkpoint_oid,
                    "generation": ctx.shared.owner.generation,
                },
            )
            while True:
                time.sleep(10)

        chain_steps.STEPS["test_issue_checkpoint"] = issue_checkpoint
        chain_engine.STEPS["test_issue_checkpoint"] = issue_checkpoint
        chain_engine.run(
            vars(pc),
            ISSUE,
            args,
            flow=flow,
            entry="issue",
            context={
                "authority": authority,
                "selected": {
                    "kind": "issue",
                    "number": ISSUE,
                    "resource": issue_resource,
                },
                "environment_id": environment_ids[mode],
                "run_id": run_ids[mode],
                "verification_delay": 0,
                "publisher_factory": lambda *_args: None,
            },
        )
        raise AssertionError(
            "first controller unexpectedly left its blocking worker node"
        )

    if mode == "takeover":
        old = authority.read(issue_resource)
        if old is None:
            raise AssertionError("issue owner disappeared before takeover")
        observation = authority.observe_staleness(issue_resource)
        for tick in range(1, 4):
            fake_time[0] = float(tick)
            observation = authority.observe_staleness(issue_resource)
        if observation is None or fake_time[0] < observation.ready_at_monotonic:
            raise AssertionError("test observer did not establish a stale issue owner")

        def build_issue(number, _a, *, restore_worktree=None, restore_state=None):
            if number != ISSUE:
                raise AssertionError("shared build did not receive the issue identity")
            if restore_worktree is None or not Path(restore_worktree).is_dir():
                raise AssertionError("issue build did not receive a restored worktree")
            worktree = Path(restore_worktree)
            if worktree.resolve().parent != pc.WT_ROOT.resolve():
                raise AssertionError(
                    "restored issue worktree is outside controller B's worktree root"
                )
            if (worktree / "tracked.txt").read_text(
                encoding="utf-8"
            ) != "unstaged issue edit\n":
                raise AssertionError("unstaged issue work was not restored")
            if git(worktree, "show", ":tracked.txt") != "staged issue edit":
                raise AssertionError("staged issue work was not restored")
            if (worktree / "new-file.txt").read_text(
                encoding="utf-8"
            ) != "allowlisted work\n":
                raise AssertionError("allowlisted issue file was not restored")
            if (
                not isinstance(restore_state, dict)
                or restore_state.get("node") != "checkpoint"
            ):
                raise AssertionError(
                    "issue workflow stage was not passed to the resumed builder"
                )
            if restore_state.get("counts", {}).get("issue_attempts") != 1:
                raise AssertionError(
                    "issue workflow counts were not passed to the resumed builder"
                )
            issue_data = restore_state.get("issue", {})
            if (
                issue_data.get("title") != "recover interrupted work"
                or issue_data.get("number") != ISSUE
            ):
                raise AssertionError(
                    "issue metadata was not passed to the resumed builder"
                )
            saved_state = restore_state.get("saved_state", {})
            if saved_state.get("retries") != {"build": 1}:
                raise AssertionError(
                    "issue retry state was not passed to the resumed builder"
                )
            write_json(
                controller_dir / "build-consumption.json",
                {"worktree": str(worktree), "restore_state": restore_state},
            )
            pc._set_shared_active_worker(worktree, None)
            database_value = read_json(database)
            database_value["draft_creations"].append(
                {"number": PR, "created_by": "controller-b"}
            )
            database_value["prs"].append(
                {
                    "number": PR,
                    "headRefName": "fix/issue-7",
                    "headRefOid": HEAD,
                    "baseRefName": "main",
                    "state": "OPEN",
                    "author": {"login": "owner"},
                    "closingIssuesReferences": [
                        {"number": ISSUE, "repository": {"nameWithOwner": REPO_SLUG}}
                    ],
                }
            )
            write_json(database, database_value)
            return {"pr": PR, "branch": "fix/issue-7"}

        pc.build_issue = build_issue
        flow = {
            "start": "recover",
            "nodes": {
                "recover": {"do": "shared_recover", "next": {"issue": "verify"}},
                "verify": {
                    "do": "shared_issue_verify",
                    "next": {"verified": "restore"},
                },
                "restore": {
                    "do": "shared_restore",
                    "next": {"restored": "reconcile", "none": "reconcile"},
                },
                "reconcile": {
                    "do": "shared_reconcile",
                    "next": {"issue_without_pr": "build"},
                },
                "build": {
                    "do": "shared_build",
                    "count": "build_nodes",
                    "next": {"pr_opened": "handoff"},
                },
                "handoff": {
                    "do": "shared_handoff",
                    "next": {"pr_claim_established": "pr_verify"},
                },
                "pr_verify": {
                    "do": "shared_handoff_verify",
                    "next": {"verified": "pr_restore"},
                },
                "pr_restore": {
                    "do": "shared_handoff_restore",
                    "next": {"none": "release", "restored": "release"},
                },
                "release": {
                    "do": "shared_release_issue",
                    "next": {"released": "checkpoint_pr"},
                },
                "checkpoint_pr": {
                    "do": "test_pr_checkpoint",
                    "count": "rounds",
                    "next": {},
                },
            },
            "end_states": {
                "READY": {"group": "waiting", "means": "ready for integration resume"}
            },
            "limits": {},
        }

        def pr_checkpoint(ctx, _args):
            # The handoff transferred ownership but did not discard the restored issue worktree.
            active_worktree = getattr(ctx.shared.restored_checkpoint, "worktree", None)
            if active_worktree is None:
                raise AssertionError(
                    "issue checkpoint worktree was not retained across handoff"
                )
            pc._set_shared_active_worker(active_worktree, None)
            ctx.info = pc.pr_info(PR)
            ctx.head = ctx.first_head = HEAD
            state_path = pc.state_path(PR)
            write_json(
                state_path,
                {
                    "status": "READY",
                    "head": HEAD,
                    "gate_head": HEAD,
                    "reviewed_head": HEAD,
                    "round": 2,
                    "last_verdict": "PASS",
                    "gate_kind": "human",
                    "screenshot_head": HEAD,
                    "screenshot_evidence_sha256": "a" * 64,
                    "screenshot_verdict": "approved",
                    "branch": "fix/issue-7",
                    "base": "main",
                    "pr": PR,
                },
            )
            ctx.counts["rounds"] = 2
            ctx.ended = "READY"
            return "ended"

        chain_steps.STEPS["test_pr_checkpoint"] = pr_checkpoint
        chain_engine.STEPS["test_pr_checkpoint"] = pr_checkpoint
        chain_engine.run(
            vars(pc),
            ISSUE,
            args,
            flow=flow,
            entry="issue",
            context={
                "authority": authority,
                "selected": {
                    "kind": "issue",
                    "number": ISSUE,
                    "resource": issue_resource,
                    "snapshot": old,
                },
                "stale_observation": observation,
                "environment_id": environment_ids[mode],
                "run_id": run_ids[mode],
                "verification_delay": 0,
                "publisher_factory": lambda *_args: None,
            },
        )
        raise AssertionError(
            "takeover controller unexpectedly left its blocking worker node"
        )

    if mode == "resume":

        def assert_resumed(ctx, _args):
            restored = ctx.shared.restored_checkpoint
            if restored is None or not restored.worktree.is_dir():
                raise AssertionError(
                    "PR resume did not use a distinct restored worktree"
                )
            if restored.worktree.resolve().parent != pc.WT_ROOT.resolve():
                raise AssertionError(
                    "PR worktree was not created under controller A's fresh root"
                )
            if (restored.worktree / "tracked.txt").read_text(
                encoding="utf-8"
            ) != "unstaged issue edit\n":
                raise AssertionError("PR checkpoint lost the unstaged workspace state")
            if git(restored.worktree, "show", ":tracked.txt") != "staged issue edit":
                raise AssertionError("PR checkpoint lost the staged index")
            if (restored.worktree / "new-file.txt").read_text(
                encoding="utf-8"
            ) != "allowlisted work\n":
                raise AssertionError(
                    "PR checkpoint lost its allowlisted untracked file"
                )
            if ctx.prev.get("status") != "READY" or ctx.prev.get("gate_head") != HEAD:
                raise AssertionError("head-bound gate state was not restored")
            if ctx.head != HEAD or ctx.first_head != HEAD:
                raise AssertionError(
                    "resume did not bind evidence to the current PR head"
                )
            if ctx.counts.get("rounds") != 2:
                raise AssertionError("resume did not restore workflow counts")
            if ctx.shared.restored_state.get("pull_request", {}).get("number") != PR:
                raise AssertionError("PR metadata was not restored from the checkpoint")
            evidence = ctx.shared.gate_evidence
            if (
                evidence.get("screenshot_head") != HEAD
                or evidence.get("screenshot_verdict") != "approved"
            ):
                raise AssertionError(
                    "head-bound screenshot gate evidence was not restored"
                )
            write_json(
                controller_dir / "resume-consumption.json",
                {
                    "worktree": str(restored.worktree),
                    "head": ctx.head,
                    "counts": dict(ctx.counts),
                    "state": ctx.prev,
                    "gate_evidence": evidence,
                    "pull_request": ctx.shared.restored_state.get("pull_request"),
                },
            )
            return "ok"

        chain_steps.STEPS["test_assert_resumed"] = assert_resumed
        chain_engine.STEPS["test_assert_resumed"] = assert_resumed
        flow = {
            "start": "select",
            "nodes": {
                "select": {"do": "shared_select", "next": {"pr": "reconcile_claim"}},
                "reconcile_claim": {
                    "do": "shared_candidate_reconcile",
                    "next": {"ready": "claim"},
                },
                "claim": {"do": "shared_claim", "next": {"pr_acquired": "verify"}},
                "verify": {"do": "shared_pr_verify", "next": {"verified": "restore"}},
                "restore": {
                    "do": "shared_pr_restore",
                    "next": {"restored": "reconcile", "none": "reconcile"},
                },
                "reconcile": {
                    "do": "shared_pr_reconcile",
                    "next": {"pr_ready": "dispatch"},
                },
                "dispatch": {
                    "do": "shared_resume_dispatch",
                    "next": {"resume_land_audit": "assert"},
                },
                "assert": {"do": "test_assert_resumed", "next": {"ok": "DONE"}},
            },
            "end_states": {"DONE": {"group": "finished", "means": "test resumed"}},
            "limits": {},
        }
        chain_engine.run(
            vars(pc),
            PR,
            args,
            flow=flow,
            entry="resume",
            context={
                "authority": authority,
                "environment_id": environment_ids[mode],
                "run_id": run_ids[mode],
                "verification_delay": 0,
                "publisher_factory": lambda *_args: None,
            },
        )
        return

    raise ValueError(f"unknown child mode {mode!r}")


class SharedResumeIntegrationTest(unittest.TestCase):
    def test_killed_controller_takeover_restores_issue_and_pr_without_duplicate_draft(
        self,
    ):
        with tempfile.TemporaryDirectory(
            prefix="shared-resume-integration-"
        ) as temporary:
            root = Path(temporary).resolve()
            _remote, clone_a, clone_b = build_fixture(root)
            controller_a = root / "a-run-1"
            controller_b = root / "b-run-1"
            controller_a2 = root / "a-run-2"

            first = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(TEST_FILE),
                    "--child",
                    "first",
                    str(root),
                    str(clone_a),
                    str(controller_a),
                ],
                env=child_environment(clone_a, controller_a),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                wait_for(root / "controller-a-ready.json", first)
                active = [read_json(path) for path in (controller_a / "work/active-runs").glob("*.json")]
                self.assertEqual([(row["kind"], row["number"], row["pid"]) for row in active], [("issue", ISSUE, first.pid)])
            finally:
                first.kill()
                first.communicate(timeout=10)
            self.assertIsNotNone(read_json(root / "controller-a-ready.json"))

            takeover = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(TEST_FILE),
                    "--child",
                    "takeover",
                    str(root),
                    str(clone_b),
                    str(controller_b),
                ],
                env=child_environment(clone_b, controller_b),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                wait_for(root / "controller-b-ready.json", takeover)
                active = [read_json(path) for path in (controller_b / "work/active-runs").glob("*.json")]
                self.assertEqual([(row["kind"], row["number"], row["pid"]) for row in active], [("pr", PR, takeover.pid)])
            finally:
                takeover.kill()
                takeover.communicate(timeout=10)

            build_use = read_json(controller_b / "build-consumption.json")
            self.assertIsNotNone(build_use)
            self.assertEqual(build_use["restore_state"]["node"], "checkpoint")
            self.assertEqual(build_use["restore_state"]["counts"]["issue_attempts"], 1)
            self.assertEqual(build_use["restore_state"]["issue"]["number"], ISSUE)
            self.assertTrue(
                Path(build_use["worktree"]).is_relative_to(controller_b / "worktrees")
            )

            resume = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(TEST_FILE),
                    "--child",
                    "resume",
                    str(root),
                    str(clone_a),
                    str(controller_a2),
                ],
                env=child_environment(clone_a, controller_a2),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(resume.returncode, 0, resume.stdout + resume.stderr)
            self.assertEqual(list((controller_a2 / "work/active-runs").glob("*.json")), [])

            consumed = read_json(controller_a2 / "resume-consumption.json")
            self.assertIsNotNone(consumed, resume.stdout + resume.stderr)
            self.assertEqual(consumed["head"], HEAD)
            self.assertEqual(consumed["counts"]["rounds"], 2)
            self.assertEqual(consumed["gate_evidence"]["screenshot_head"], HEAD)
            creations = read_json(root / "remote-state.json")["draft_creations"]
            self.assertEqual(
                len(creations), 1, "takeover must reconcile the existing draft PR"
            )
            self.assertEqual(creations[0]["number"], PR)
            self.assertTrue(
                Path(consumed["worktree"]).is_relative_to(controller_a2 / "worktrees")
            )
            self.assertNotEqual(consumed["worktree"], build_use["worktree"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5]))
    else:
        unittest.main()
