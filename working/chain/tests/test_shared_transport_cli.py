"""Shared CLI publication against a local SSH-backed bare GitHub fixture.

This is a transport integration test, not a live GitHub test. The CLI uses its
normal shared workflow, authority refs, and controlled publishers; a fake GH
transport records a PR and deliberately drops the create response.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from template_config import copy_template

ROOT = Path(__file__).resolve().parents[2]
REPO = "example-org/example-repo"
ISSUE = 17
PR = 71
LANDING_BASE = "rehearsal/isolated-base"


def run(*args, cwd=None, env=None, check=True):
    result = subprocess.run(
        list(map(str, args)), cwd=cwd, env=env, text=True,
        capture_output=True, check=False,
    )
    if check and result.returncode:
        raise AssertionError(f"command failed: {args!r}\n{result.stdout}\n{result.stderr}")
    return result


def git(path, *args, env=None):
    base = {
        "GIT_AUTHOR_NAME": "shared CLI test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "shared CLI test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    return run("git", "-C", path, *args, env={**os.environ, **base, **(env or {})}).stdout.strip()


def fixture(root: Path, mode: str):
    bare, seed, checkout = root / "remote.git", root / "seed", root / "checkout"
    run("git", "init", "--quiet", "--bare", "--initial-branch=main", bare)
    run("git", "init", "--quiet", "-b", "main", seed)
    git(seed, "config", "user.name", "fixture")
    git(seed, "config", "user.email", "fixture@example.invalid")
    (seed / "README.md").write_text("fixture\n", encoding="utf-8")
    git(seed, "add", "README.md")
    git(seed, "commit", "--quiet", "-m", "base")
    git(seed, "remote", "add", "origin", bare)
    target = LANDING_BASE if mode.startswith("landing-") else "main"
    if target != "main":
        git(seed, "switch", "--quiet", "-c", target)
        git(seed, "commit", "--quiet", "--allow-empty", "-m", "configured base only")
        git(seed, "push", "--quiet", "origin", target)
        git(seed, "switch", "--quiet", "main")
        git(seed, "commit", "--quiet", "--allow-empty", "-m", "default branch only")
    base = git(seed, "rev-parse", target)
    git(seed, "push", "--quiet", "origin", "main")
    run("git", "clone", "--quiet", bare, checkout)
    git(checkout, "config", "user.name", "fixture")
    git(checkout, "config", "user.email", "fixture@example.invalid")
    single_branch, single_head = "topic/transport-fixture", None
    if mode == "single" or mode.startswith("landing-"):
        git(checkout, "switch", "--quiet", "-c", single_branch, f"origin/{target}")
        (checkout / "existing.txt").write_text("existing PR\n", encoding="utf-8")
        git(checkout, "add", "existing.txt")
        git(checkout, "commit", "--quiet", "-m", "test: existing PR fixture")
        single_head = git(checkout, "rev-parse", "HEAD")
        git(checkout, "push", "--quiet", "origin", f"HEAD:refs/heads/{single_branch}")
        git(checkout, "push", "--quiet", "origin", f"HEAD:refs/pull/{PR}/head")
        git(checkout, "switch", "--quiet", "main")

    ssh = root / "test-ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *git-upload-pack*) exec git-upload-pack \"$PR_CHAIN_TEST_BARE\" ;;\n"
        "  *git-receive-pack*) exec git-receive-pack \"$PR_CHAIN_TEST_BARE\" ;;\n"
        "  *) echo unsupported test SSH operation >&2; exit 2 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    ssh.chmod(0o755)
    git(checkout, "remote", "set-url", "origin", "git@github.com:example-org/example-repo.git")

    config = root / "config"
    copy_template(config)
    settings_path = config / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["repo"].update(slug=REPO, checkout=str(checkout), default_branch=target, python=sys.executable)
    settings["accounts"].update(
        authors=["controller"], trusted=["controller"], merger="controller",
        approver_of={"controller": "approver"},
    )
    settings["paths"].update(
        work=str(root / "work"), worktree_root=str(root / "worktrees"), lane_root=str(root / "worktrees")
    )
    settings["land"].update(mode="batch" if mode == "batch" else "pr", batch_branch_prefix="merge-flow/batch")
    settings_path.write_text(json.dumps(settings), encoding="utf-8")

    environment_path = config / "environments.json"
    environment = json.loads(environment_path.read_text(encoding="utf-8"))
    environment["discovery"]["enabled"] = False
    environment["records"] = []
    environment_path.write_text(json.dumps(environment), encoding="utf-8")

    if mode == "single":
        workflow_path = config / "workflow.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        workflow["ownership_verification"]["wait_seconds"] = 0
        workflow["parallel_services"]["heartbeat"]["interval_seconds"] = 3600
        workflow["parallel_services"]["checkpoint"]["interval_seconds"] = 3600
        workflow["limits"]["max_steps"]["value"] = 30
        workflow["nodes"] = {
            "stop": {"do": "stop_file", "next": {"stop": "STOPPED", "go": "select"}},
            "select": {"do": "shared_select", "next": {"issue": "IDLE", "pr": "candidate", "stale": "ERROR", "none": "IDLE", "build_disabled": "IDLE", "error": "ERROR"}},
            "candidate": {"do": "shared_candidate_reconcile", "next": {"ready": "claim", "none": "IDLE", "unresolved": "ERROR"}},
            "claim": {"do": "shared_claim", "next": {"issue_acquired": "ERROR", "pr_acquired": "verify", "unavailable": "CLAIMED", "stale": "ERROR", "error": "ERROR"}},
            "verify": {"do": "shared_pr_verify", "next": {"verified": "restore", "lost": "CLAIMED", "error": "RECOVERY-RETRY", "capacity_full": "IDLE"}},
            "restore": {"do": "shared_restore", "next": {"restored": "reconcile", "none": "reconcile", "invalid_or_unavailable": "RECOVERY-RETRY"}},
            "reconcile": {"do": "shared_reconcile", "next": {"pr_ready": "publish", "closed_or_merged": "CLOSED", "unknown": "RECOVERY-RETRY"}},
            "publish": {"do": "shared_transport_test_publish", "next": {"written": "DONE", "error": "RECOVERY-RETRY"}},
        }
        workflow["start"] = "stop"
        means = "fixture terminal state"
        workflow["end_states"] = {
            name: {"group": "completed", "means": means}
            for name in ("DONE", "IDLE", "ERROR", "CLAIMED", "RECOVERY-RETRY", "CLOSED", "STOPPED")
        }
        workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
    elif mode.startswith("landing-"):
        workflow_path = config / "workflow.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        workflow["ownership_verification"]["wait_seconds"] = 0
        workflow["parallel_services"]["heartbeat"]["interval_seconds"] = 3600
        workflow["parallel_services"]["checkpoint"]["interval_seconds"] = 3600
        workflow["limits"]["max_steps"]["value"] = 20
        workflow["nodes"] = {
            "stop": {"do": "stop_file", "next": {"stop": "STOPPED", "go": "select"}},
            "select": {"do": "shared_select", "next": {"issue": "IDLE", "pr": "candidate", "stale": "ERROR", "none": "IDLE", "build_disabled": "IDLE", "error": "ERROR"}},
            "candidate": {"do": "shared_candidate_reconcile", "next": {"ready": "claim", "none": "IDLE", "unresolved": "ERROR"}},
            "claim": {"do": "shared_claim", "next": {"issue_acquired": "ERROR", "pr_acquired": "verify", "unavailable": "CLAIMED", "stale": "ERROR", "error": "ERROR"}},
            "verify": {"do": "shared_pr_verify", "next": {"verified": "restore", "lost": "CLAIMED", "error": "RECOVERY-RETRY", "capacity_full": "IDLE"}},
            "restore": {"do": "shared_restore", "next": {"restored": "reconcile", "none": "reconcile", "invalid_or_unavailable": "RECOVERY-RETRY"}},
            "reconcile": {"do": "shared_reconcile", "next": {"pr_ready": "land", "closed_or_merged": "CLOSED", "unknown": "RECOVERY-RETRY"}},
            "land": {"do": "land", "next": {"merged": "MERGED", "refused": "LAND-REFUSED", "retry": "LAND-RETRY", "check_red": "LAND-REFUSED", "batch_ready": "LAND-REFUSED"}},
        }
        workflow["start"] = "stop"
        workflow["end_states"].update({
            "LAND-REFUSED": {"group": "parked", "retryable": True, "means": "fixture landing was refused"},
            "LAND-RETRY": {"group": "parked", "retryable": True, "means": "fixture landing requires retry"},
        })
        workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
    else:
        workflow_path = config / "workflow.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        workflow["ownership_verification"]["wait_seconds"] = 0
        workflow["parallel_services"]["heartbeat"]["interval_seconds"] = 3600
        workflow["parallel_services"]["checkpoint"]["interval_seconds"] = 3600
        workflow_path.write_text(json.dumps(workflow), encoding="utf-8")

    return bare, checkout, config / "config.example.json", ssh, base, single_branch, single_head


def child_main(mode: str, root: Path, bare: Path, checkout: Path, config_path: Path, ssh: Path, base: str):
    os.environ.update(
        PR_CHAIN_CONFIG=str(config_path),
        PR_CHAIN_TEST_BARE=str(bare),
        GIT_SSH_COMMAND=str(ssh),
        GIT_TERMINAL_PROMPT="0",
        KIT_REPO=REPO,
        KIT_CHECKOUT=str(checkout),
        KIT_WORK=str(root / "work"),
        PR_CHAIN_WT_ROOT=str(root / "worktrees"),
        PR_CHAIN_STATE_DIR=str(root / "github-state"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    landing_mode = mode.removeprefix("landing-") if mode.startswith("landing-") else None
    if landing_mode:
        settings_path = config_path.parent / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        fake_gh = root / "fake-gh"
        shutil.copyfile(ROOT / "chain" / "tests" / "fake_gh_landing.py", fake_gh)
        fake_gh.chmod(0o755)
        settings["tools"]["gh"] = str(fake_gh)
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        fake_modules = root / "fake-modules"
        fake_modules.mkdir()
        (fake_modules / "sitecustomize.py").write_text(
            "import os, time\n"
            "if os.environ.get('PR_CHAIN_TEST_FAKE_CLOCK'):\n"
            "    _real_time = time.time\n"
            "    _elapsed = [0.0]\n"
            "    time.time = lambda: _real_time() + _elapsed[0]\n"
            "    time.sleep = lambda seconds: _elapsed.__setitem__(0, _elapsed[0] + seconds)\n",
            encoding="utf-8",
        )
        os.environ["PYTHONPATH"] = str(fake_modules)
        os.environ["PR_CHAIN_TEST_FAKE_CLOCK"] = "1"
        os.environ["PR_CHAIN_TEST_GH_STATE"] = str(root / "fake-gh-state.json")
        os.environ["PR_CHAIN_TEST_REPO"] = REPO
        os.environ["PR_CHAIN_TEST_LANDING_MODE"] = landing_mode
        if landing_mode == "moved":
            branch = os.environ["PR_CHAIN_TEST_BRANCH"]
            git(checkout, "switch", "--quiet", branch)
            (checkout / "moved-after-review.txt").write_text("head moved during merge request\n", encoding="utf-8")
            git(checkout, "add", "moved-after-review.txt")
            git(checkout, "commit", "--quiet", "-m", "test: move head during landing")
            moved_head = git(checkout, "rev-parse", "HEAD")
            git(checkout, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}", f"HEAD:refs/pull/{PR}/head")
            git(checkout, "switch", "--quiet", "main")
            os.environ["PR_CHAIN_TEST_MOVED_HEAD"] = moved_head
    sys.path.insert(0, str(ROOT / "chain"))
    import chain_steps
    chain_steps.STEPS.setdefault("shared_transport_test_publish", lambda *_args: "error")
    import chain_engine
    chain_engine.STEPS["shared_transport_test_publish"] = chain_steps.STEPS["shared_transport_test_publish"]

    import importlib.machinery
    import importlib.util
    import subprocess as subprocess_module

    loader = importlib.machinery.SourceFileLoader("prchain_transport_test", str(ROOT / "bin" / "pr-chain"))
    spec = importlib.util.spec_from_loader("prchain_transport_test", loader)
    pc = importlib.util.module_from_spec(spec)
    loader.exec_module(pc)

    import github
    import merge_flow
    import shared_authority
    import shared_checkpoint
    import shared_steps

    class NoopGuard:
        def check(self, *_args):
            return None

        def observe(self, *_args):
            return None

    github.guard_for = lambda _env=None: NoopGuard()
    shared_steps._visibility = lambda *_args, **_kwargs: None

    class FakeGitHub:
        def __init__(self):
            self.prs = {}
            self.create_calls = []
            self.lose_create_response = True

        def spawn(self, argv, env=None, cwd=None, timeout=300, input=None):
            args = list(argv[1:]) if argv and str(argv[0]).endswith("gh") else list(argv)
            cp = subprocess_module.CompletedProcess(argv, 0, "", "")
            if args[:2] == ["api", "user"]:
                return subprocess_module.CompletedProcess(argv, 0, json.dumps({"login": "controller"}), "")
            if args[:1] == ["issue"] and args[1:2] == ["view"]:
                issue = {"number": ISSUE, "title": "transport fixture", "body": "exercise the shared writer", "state": "OPEN",
                         "labels": [{"name": "bug"}, {"name": "status/ready-for-agent"}], "assignees": []}
                return subprocess_module.CompletedProcess(argv, 0, json.dumps(issue), "")
            if args[:2] == ["pr", "list"]:
                rows = list(self.prs.values()) if "--head" in args else []
                return subprocess_module.CompletedProcess(argv, 0, json.dumps(rows), "")
            if args[:2] == ["pr", "edit"]:
                number = int(args[2])
                labels = self.prs[number].setdefault("labels", [])
                label = self.option(args, "--add-label")
                if label and label not in [entry["name"] for entry in labels]:
                    labels.append({"name": label})
                return cp
            if args[:2] == ["pr", "close"]:
                self.prs[int(args[2])]["state"] = "CLOSED"
                return cp
            if args[:2] == ["pr", "comment"]:
                number = int(args[2])
                body_path = self.option(args, "--body-file", "-F")
                body = Path(body_path).read_text(encoding="utf-8") if body_path else ""
                comments = self.prs[number].setdefault("comments", [])
                comments.append(body)
                url = f"{self.prs[number]['html_url']}#issuecomment-{len(comments)}"
                return subprocess_module.CompletedProcess(argv, 0, url, "")
            if args[:2] == ["pr", "view"]:
                number = int(args[2])
                if number not in self.prs:
                    return subprocess_module.CompletedProcess(argv, 1, "", "not found")
                return subprocess_module.CompletedProcess(argv, 0, json.dumps(self.prs[number]), "")
            if args[:2] == ["pr", "create"]:
                repo = self.option(args, "-R", "--repo")
                head = self.option(args, "--head")
                branch_oid = run("git", "--git-dir", bare, "rev-parse", f"refs/heads/{head}").stdout.strip()
                body_path = self.option(args, "--body-file", "-F")
                if body_path:
                    body = Path(body_path).read_text(encoding="utf-8")
                else:
                    body = self.option(args, "--body", "-b") or ""
                number = PR if mode == "single" else 900
                row = {
                    "number": number,
                    "title": self.option(args, "--title") or "batch window",
                    "body": body,
                    "state": "OPEN",
                    "isDraft": "--draft" in args,
                    "url": f"https://github.com/{repo}/pull/{number}",
                    "html_url": f"https://github.com/{repo}/pull/{number}",
                    "author": {"login": "controller", "type": "User"},
                    "user": {"login": "controller", "type": "User"},
                    "headRefName": head,
                    "headRefOid": branch_oid,
                    "baseRefName": self.option(args, "--base"),
                    "head": {"ref": head, "sha": branch_oid, "repo": {"full_name": repo}},
                    "base": {"ref": self.option(args, "--base"), "repo": {"full_name": repo}},
                    "labels": [],
                    "reviewDecision": "APPROVED",
                    "closingIssuesReferences": [],
                    "files": [],
                    "additions": 1,
                    "deletions": 0,
                    "mergeStateStatus": "CLEAN",
                    "isCrossRepository": False,
                }
                self.prs[number] = row
                self.create_calls.append((repo, head, row["baseRefName"], body))
                url = row["url"] + "\n"
                if self.lose_create_response:
                    self.lose_create_response = False
                    return subprocess_module.CompletedProcess(argv, 1, "", "connection reset after accepting create")
                return subprocess_module.CompletedProcess(argv, 0, url, "")
            if args[:1] == ["api"] and len(args) > 1 and "/rules/branches/" in args[1]:
                return subprocess_module.CompletedProcess(argv, 0, "[]", "")
            if args[:1] == ["api"] and len(args) > 1 and args[1].endswith("/protection"):
                return subprocess_module.CompletedProcess(argv, 0, "{}", "")
            if args[:1] == ["api"] and len(args) > 1 and "/pulls?" in args[1]:
                return subprocess_module.CompletedProcess(argv, 0, json.dumps([list(self.prs.values())]), "")
            if args[:1] == ["api"] and args[1:2] == ["rate_limit"]:
                return subprocess_module.CompletedProcess(argv, 0, json.dumps({}), "")
            return subprocess_module.CompletedProcess(argv, 2, "", f"unexpected fake GitHub call: {args!r}")

        @staticmethod
        def option(args, *flags):
            for index, value in enumerate(args[:-1]):
                if value in flags:
                    return args[index + 1]
            return None

    fake = FakeGitHub()
    github.set_spawn(fake.spawn)

    if mode == "single" or landing_mode:
        target = LANDING_BASE if landing_mode else "main"
        branch = os.environ["PR_CHAIN_TEST_BRANCH"]
        head = os.environ["PR_CHAIN_TEST_HEAD"]
        fake.prs[PR] = {
            "number": PR, "title": "existing fixture PR", "body": "existing PR",
            "state": "OPEN", "isDraft": False, "url": f"https://github.com/{REPO}/pull/{PR}",
            "html_url": f"https://github.com/{REPO}/pull/{PR}",
            "author": {"login": "controller"}, "user": {"login": "controller", "type": "User"},
            "headRefName": branch, "headRefOid": head, "baseRefName": target,
            "head": {"ref": branch, "sha": head, "repo": {"full_name": REPO}},
            "base": {"ref": target, "repo": {"full_name": REPO}},
            "labels": [], "reviewDecision": "APPROVED", "closingIssuesReferences": [], "files": [],
            "additions": 1, "deletions": 0, "mergeStateStatus": "CLEAN", "isCrossRepository": False,
            "baseRefOid": base, "statusCheckRollup": [], "merged": False,
            "mergedBy": None, "mergeCommit": None,
        }

        class FixtureClient:
            def prs(self, state="open", **_kwargs):
                return [row for row in fake.prs.values() if row["state"] == "OPEN"]

        pc.gh_client = lambda: FixtureClient()
        def pr_info(number, *, fresh=False):
            row = dict(fake.prs[number])
            if landing_mode == "wrong-base" and not fresh:
                row["baseRefName"] = target
            return row
        pc.pr_info = pr_info
        pc.branch_head = lambda info: info["headRefOid"]
        pc.is_our_author = lambda author: author == "controller"
        pc.exclusion = lambda *_args, **_kwargs: None
        if mode == "single":
            # This graph dispatches a controller-side GitHub write and starts no model worker.
            # The worker entry and container suites exercise host capability checks.
            pc.shared_validate_runner = lambda: None
            def publish_probe(ctx, _args):
                proc = ctx.pc.sh(
                    "gh", "pr", "edit", str(ctx.pr), "-R", REPO,
                    "--add-label", "pr-chain/transport-test", check=True,
                )
                if proc.returncode:
                    return "error"
                labels = {entry["name"] for entry in fake.prs[ctx.pr]["labels"]}
                return "written" if "pr-chain/transport-test" in labels else "error"

            chain_steps.STEPS["shared_transport_test_publish"] = publish_probe
            chain_engine.STEPS["shared_transport_test_publish"] = publish_probe
            sys.argv = [str(ROOT / "bin" / "pr-chain"), "run", str(PR), "--no-post"]
            pc.main()
            assert fake.create_calls == [], fake.create_calls
            assert "pr-chain/transport-test" in {entry["name"] for entry in fake.prs[PR]["labels"]}
            saved = shared_authority.SharedAuthority.from_config(pc.config.SHARED_CONFIG, checkout).read(
                shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, PR)
            )
            assert saved is not None and saved.record.lifecycle.value == "released", saved
            return

        if landing_mode == "wrong-base":
            fake.prs[PR]["baseRefName"] = fake.prs[PR]["base"]["ref"] = "main"
        state_path = Path(os.environ["PR_CHAIN_TEST_GH_STATE"])
        state_path.write_text(json.dumps({"pr": fake.prs[PR], "reviews": [], "statuses": []}), encoding="utf-8")

        original_reconcile = shared_steps.STEPS["shared_reconcile"]

        def prepare_land(ctx, args):
            outcome = original_reconcile(ctx, args)
            if outcome == "pr_ready":
                ctx.head = ctx.info["headRefOid"]
                ctx.reviewer = "fixture-reviewed-head"
            return outcome

        shared_steps.STEPS["shared_reconcile"] = prepare_land
        sys.argv = [str(ROOT / "bin" / "pr-chain"), "land", str(PR), "--no-post"]
        previous_cwd = Path.cwd()
        os.chdir(checkout)
        try:
            pc.main()
        finally:
            os.chdir(previous_cwd)
        state = json.loads(state_path.read_text(encoding="utf-8"))
        calls = state.get("merge_calls", [])
        if landing_mode == "wrong-base":
            auth = shared_authority.SharedAuthority.from_config(pc.config.SHARED_CONFIG, checkout)
            resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, PR)
            assert auth.read(resource) is None
            assert not calls and not state["statuses"] and not state["reviews"]
            return
        if landing_mode == "retargeted":
            assert state["pr"]["baseRefName"] == "main", state["pr"]
            assert state["pr"]["state"] == "OPEN" and not calls, calls
            assert not state["statuses"] and not state["reviews"], state
            return
        assert len(calls) == 1, calls
        merge_call = calls[0]
        pinned_head = merge_call[merge_call.index("--match-head-commit") + 1]
        assert pinned_head == head, (pinned_head, head)
        if landing_mode == "unconfirmed":
            assert state["pr"]["state"] == "OPEN" and not state.get("merge_results"), state
            assert not (root / "work" / "landings.jsonl").exists()
            auth = shared_authority.SharedAuthority.from_config(pc.config.SHARED_CONFIG, checkout)
            resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, PR)
            pending = auth.read(resource)
            assert pending.record.pending_effect["details"]["base"] == target
            ctx = SimpleNamespace(pc=pc, shared=SimpleNamespace(authority=auth, config=pc.config.SHARED_CONFIG, owner=None))
            github.set_spawn(pc._spawn)
            assert not shared_steps._reconcile_pending_effect(ctx, pending)
            state["pr"].update(merged=True, state="MERGED")
            state["pr"]["base"]["ref"] = "main"
            state_path.write_text(json.dumps(state))
            assert not shared_steps._reconcile_pending_effect(ctx, pending)
            state["pr"]["base"]["ref"] = target
            state_path.write_text(json.dumps(state))
            assert shared_steps._reconcile_pending_effect(ctx, pending)
            assert auth.read(resource).record.pending_effect is None
            assert len(json.loads(state_path.read_text())["merge_calls"]) == 1
            return
        if landing_mode == "success":
            assert state["pr"]["state"] == "MERGED" and state["pr"]["merged"] is True, state["pr"]
            assert state["pr"]["mergeCommit"]["oid"]
            assert git(bare, "rev-parse", f"refs/heads/{target}") == state["pr"]["mergeCommit"]["oid"]
            assert state["merge_results"] == [{
                "pinned_head": head, "status": 200,
                "merge_commit": state["pr"]["mergeCommit"]["oid"],
            }], state["merge_results"]
            assert state["statuses"] == [head]
            assert state["reviews"] == [{
                "state": "APPROVED", "commit_id": head,
                "user": {"login": "approver"},
            }], state["reviews"]
        else:
            moved_head = os.environ["PR_CHAIN_TEST_MOVED_HEAD"]
            assert state["pr"]["state"] == "OPEN" and state["pr"]["headRefOid"] == moved_head, state["pr"]
            assert pinned_head != moved_head
            assert state["pr"].get("merged") is not True, state["pr"]
            assert state["merge_results"] == [{"pinned_head": pinned_head, "status": 422}], state["merge_results"]
        saved = shared_authority.SharedAuthority.from_config(pc.config.SHARED_CONFIG, checkout).read(
            shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, PR)
        )
        assert saved is not None, saved
        return

    # Batch mode seeds a real, parked BATCH-READY claim and a gate checkpoint.
    branch = "fix/issue-23-batch-fixture"
    git(checkout, "switch", "--quiet", "-c", branch, "main")
    (checkout / "tests").mkdir(exist_ok=True)
    (checkout / "tests" / "test_batch.txt").write_text("approved head\n", encoding="utf-8")
    git(checkout, "add", "tests/test_batch.txt")
    git(checkout, "commit", "--quiet", "-m", "test: batch fixture")
    head = git(checkout, "rev-parse", "HEAD")
    git(checkout, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
    git(checkout, "push", "--quiet", "origin", "HEAD:refs/pull/23/head")
    git(checkout, "switch", "--quiet", "main")

    authority = shared_authority.SharedAuthority.from_config(pc.config.SHARED_CONFIG, checkout)
    resource = shared_authority.ResourceIdentity(REPO, shared_authority.ResourceKind.PR, 23)
    initial = authority.acquire(resource, "seed-environment", "seed-run", owned_branch_ref=f"refs/heads/{branch}")
    config_version = shared_steps.checkpoint_config_version(pc.config.SHARED_CONFIG)
    checkpoint = shared_checkpoint.capture_checkpoint(
        checkout,
        repository=REPO,
        resource=resource,
        generation=initial.record.generation,
        run_id=initial.record.run_id,
        stage="land",
        config_version=config_version,
        workflow_state={
            "node": "land",
            "counts": {"rounds": 2},
            "head": head,
            "saved_state": {
                "status": "BATCH-READY",
                "head": head,
                "gate_head": head,
                "reviewed_head": head,
                "reviewer": "review, audit",
                "branch": branch,
                "base": "main",
            },
        },
        operation_id="fixture-batch-checkpoint",
    )
    result = shared_checkpoint.publish_checkpoint(
        authority,
        resource,
        checkpoint,
        checkpoint_ref=shared_checkpoint.checkpoint_ref_for(resource, initial.record.generation, initial.record.run_id),
        expected_checkpoint_oid=None,
    )
    assert result.status == "confirmed", result
    authority.park(resource, initial.record.generation, initial.record.run_id,
                   reason="ready for batch fixture", wake_condition="status:BATCH-READY", stage="land")

    pc.set_state(23, status="BATCH-READY", head=head, gate_head=head, reviewer="review, audit", branch=branch)

    class FixtureClient:
        def prs(self, state="open", **_kwargs):
            return [row for row in fake.prs.values() if row["state"] == "OPEN"]

        def issues(self, **_kwargs):
            return []

    pr_row = {
        "number": 23, "title": "batch fixture", "body": "Fixes #23", "state": "OPEN", "isDraft": False,
        "url": f"https://github.com/{REPO}/pull/23", "author": {"login": "controller"},
        "headRefName": branch, "headRefOid": head, "baseRefName": "main", "labels": [],
        "reviewDecision": "APPROVED", "closingIssuesReferences": [], "files": [{"path": "tests/test_batch.txt"}],
        "additions": 1, "deletions": 0, "mergeStateStatus": "CLEAN", "isCrossRepository": False,
    }
    fake.prs[23] = {
        **pr_row,
        "head": {"ref": branch, "sha": head, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "html_url": pr_row["url"],
        "user": {"login": "controller", "type": "User"},
    }
    pc.gh_client = lambda: FixtureClient()
    pc.list_prs = lambda: [pr_row]
    pc.rank = lambda rows, *_args, **_kwargs: list(rows)
    pc.pr_info = lambda number, *, fresh=False: dict(fake.prs[number])
    pc.branch_head = lambda info: info["headRefOid"]
    pc.is_our_author = lambda author: author == "controller"
    pc.exclusion = lambda *_args, **_kwargs: None
    pc.batch_pr_reason = lambda *_args, **_kwargs: None
    pc.pr_state = lambda number: fake.prs.get(number, {}).get("state")
    pc.set_shared_operation_scope("batch-fixture")
    merge_flow._linked_issues = lambda *_args: []
    chain_calls = []

    def run_chain_fixture(number, _args, *, entry, **_kwargs):
        chain_calls.append((number, entry))
        return "IDLE"

    pc.run_chain = run_chain_fixture

    sys.argv = [str(ROOT / "bin" / "pr-chain"), "resume", "--count", "1"]
    pc.main()
    assert len(fake.create_calls) == 1, fake.create_calls
    batch_row = fake.prs[900]
    batch_branch = batch_row["headRefName"]
    assert batch_branch.startswith("merge-flow/batch-"), batch_row
    planned_ref = f"refs/heads/{batch_branch}"
    planned_oid = authority.store.read_ref(planned_ref)
    assert planned_oid is not None and planned_oid == batch_row["headRefOid"], (planned_oid, batch_row)

    # A real subsequent push moves the approved member branch after the lost PR-create response.
    mover = root / "mover"
    run("git", "clone", "--quiet", bare, mover)
    git(mover, "config", "user.name", "head mover")
    git(mover, "config", "user.email", "mover@example.invalid")
    git(mover, "switch", "--quiet", branch)
    (mover / "tests" / "test_batch.txt").write_text("moved after batch open\n", encoding="utf-8")
    git(mover, "commit", "--quiet", "-am", "test: move approved head")
    moved_head = git(mover, "rev-parse", "HEAD")
    git(mover, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}", "HEAD:refs/pull/23/head")
    fake.prs[23]["headRefOid"] = moved_head
    fake.prs[23]["head"]["sha"] = moved_head
    pr_row["headRefOid"] = moved_head

    sys.argv = [str(ROOT / "bin" / "pr-chain"), "resume", "--count", "1"]
    pc.main()
    # The batch step holds its lock, so it only notes the long chain (#741).
    assert chain_calls == [], chain_calls
    assert [(f["pr"], f["head"]) for f in json.loads(pc.BATCH.read_text())["fix"]] == [(23, moved_head)], pc.BATCH.read_text()
    assert len(fake.create_calls) == 1, "lost create receipt must not cause a second batch PR"
    assert fake.prs[900]["state"] == "CLOSED", fake.prs[900]
    comments = fake.prs[900]["comments"]
    assert any("changed or left the batch" in comment for comment in comments), comments
    assert authority.store.read_ref(planned_ref) is None, "closed batch branch should be deleted after its moved member leaves"
    batch_claim = authority.read(resource)
    assert batch_claim is not None and batch_claim.record.wake_condition == "status:BATCH-READY", batch_claim

    # The next pass starts it, once.
    sys.argv = [str(ROOT / "bin" / "pr-chain"), "resume", "--count", "1"]
    pc.main()
    assert chain_calls == [(23, "resume")], chain_calls


class SharedTransportCliTests(unittest.TestCase):
    def run_child(self, mode):
        with tempfile.TemporaryDirectory(prefix=f"shared-transport-{mode}-") as name:
            root = Path(name)
            bare, checkout, config_path, ssh, base, branch, head = fixture(root, mode)
            main_before = git(bare, "rev-parse", "refs/heads/main")
            env = os.environ.copy()
            env.update(
                PR_CHAIN_CONFIG=str(config_path),
                PR_CHAIN_TEST_BARE=str(bare),
                GIT_SSH_COMMAND=str(ssh),
                GIT_TERMINAL_PROMPT="0",
                KIT_REPO=REPO,
                KIT_CHECKOUT=str(checkout),
                KIT_WORK=str(root / "work"),
                PR_CHAIN_WT_ROOT=str(root / "worktrees"),
                PR_CHAIN_STATE_DIR=str(root / "github-state"),
                PYTHONDONTWRITEBYTECODE="1",
                PR_CHAIN_TEST_BRANCH=branch or "",
                PR_CHAIN_TEST_HEAD=head or "",
            )
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--child", mode, str(root), str(bare), str(checkout), str(config_path), str(ssh), base],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=600,  # only a hang reaches it, also on a busy computer (#837)
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)
            if mode == "single":
                self.assertIn("RESULT: DONE", result.stdout)
            elif mode == "landing-success":
                self.assertIn("RESULT: MERGED", result.stdout)
            elif mode == "landing-wrong-base":
                self.assertIn("RESULT: ERROR", result.stdout)
            elif mode in ("landing-moved", "landing-retargeted", "landing-unconfirmed"):
                self.assertRegex(result.stdout, r"RESULT: (?:RECOVERY-RETRY|LAND-REFUSED)")
            elif mode == "batch":
                self.assertIn("has a new push since its approval: it leaves the batch flow", result.stdout)
                self.assertIn("RESULT: [(23, 'IDLE')]", result.stdout)
            else:
                self.assertIn("command stopped safely", result.stdout)
            if mode.startswith("landing-"):
                self.assertEqual(git(bare, "rev-parse", "refs/heads/main"), main_before)
                self.assertEqual(git(checkout, "rev-parse", "HEAD"), main_before)
                if mode != "landing-success":
                    self.assertEqual(git(bare, "rev-parse", f"refs/heads/{LANDING_BASE}"), base)

    def test_existing_pr_cli_routes_shared_label_write_through_publisher(self):
        self.run_child("single")

    def test_batch_resume_cli_fences_window_and_stops_after_head_moves(self):
        self.run_child("batch")

    def test_normal_land_cli_merges_only_the_pinned_head(self):
        self.run_child("landing-success")

    def test_normal_land_cli_rejects_a_head_move_at_merge(self):
        self.run_child("landing-moved")

    def test_normal_land_cli_stops_if_pr_retargets_to_main_before_approval(self):
        self.run_child("landing-retargeted")

    def test_explicit_land_of_pr_on_another_base_stops_before_acquisition(self):
        self.run_child("landing-wrong-base")

    def test_normal_land_cli_requires_github_to_confirm_merge_after_request(self):
        self.run_child("landing-unconfirmed")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        _, _, mode, root, bare, checkout, config_path, ssh, base = sys.argv
        child_main(mode, Path(root), Path(bare), Path(checkout), Path(config_path), Path(ssh), base)
    else:
        unittest.main()
