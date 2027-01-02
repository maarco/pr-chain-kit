"""Shared ownership steps for the opt-in split-manifest workflow.

The normal ``flow.json`` path remains local and unchanged.  When the loader
provides ``config.SHARED_CONFIG``, these handlers make ownership explicit
before a resource enters the existing PR graph.  Remote writes are expected to
go through the controller publisher installed by ``bin/pr-chain``; this module
does not issue raw GitHub writes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import nullcontext
from copy import copy, deepcopy
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import config
import issue_branches
import place_log
from github import Limited
from shared_authority import RefStoreError


class SharedStepError(RuntimeError):
    """A shared operation could not be established without guessing."""


_LIVE_CLAIM_LIFECYCLES = {"active", "claimed", "working", "running", "transferring"}


def _settings(ctx, node=None):
    workflow = ctx.shared.workflow
    return (workflow.get("nodes") or {}).get(node or ctx.node, {}).get("settings") or {}


def _new_authority(ctx):
    injected = ctx.external_context.get("authority")
    if injected is not None:
        return injected
    validate = getattr(ctx.pc, "shared_validate_repository", None)
    if callable(validate):
        validate()
    try:
        import shared_authority
    except ImportError as exc:
        raise SharedStepError("shared claim authority is unavailable") from exc
    cls = getattr(shared_authority, "SharedAuthority", None)
    factory = getattr(cls, "from_config", None)
    if callable(factory):
        return factory(ctx.shared.config, ctx.pc.CHECKOUT)
    raise SharedStepError("shared claim authority has no configuration factory")


def init(ctx):
    """Install the lazily connected runtime for split-config runs."""
    manifest = getattr(config, "SHARED_CONFIG", None)
    workflow = manifest.get("workflow")
    injected = dict(ctx.external_context or {})
    ctx.shared = SimpleNamespace(
        enabled=True,
        config=manifest,
        workflow=workflow if isinstance(workflow, dict) else {},
        authority=injected.get("authority"),
        publisher_factory=injected.get("publisher_factory"),
        owner=None,
        issue_owner=None,
        selected=injected.get("selected"),
        stale_observation=injected.get("stale_observation"),
        verified=False,
        issue=None,
        pr=None,
        resume_status=None,
        candidate_pr=None,
        candidate_prs=[],
        over_limit=False,  # this claim got its place beyond the limit, for the landing only (#835)
        approved_prs=set(),  # approved PRs this host saw while it filtered the list
        moved_prs=set(),  # AWAIT-HUMAN PRs that need a new review, ahead of new issues (#835)
        candidate_issue=None,
        issue_snapshot=None,
        pr_snapshot=None,
        issue_number=None,
        pr_number=None,
        handoff=False,
        handoff_retry=False,
        verification_delay=injected.get("verification_delay"),
    )


def _authority(ctx):
    if ctx.shared.authority is None:
        ctx.shared.authority = _new_authority(ctx)
    return ctx.shared.authority


def _resource(ctx, kind, number):
    if kind == "repository" and number is None:
        try:
            import shared_authority

            return shared_authority.ResourceIdentity(
                ctx.pc.REPO, shared_authority.ResourceKind.REPOSITORY
            )
        except (ImportError, AttributeError, TypeError, ValueError) as exc:
            raise SharedStepError(
                "repository ownership identity type is unavailable"
            ) from exc
    if type(number) is not int or number < 1:
        raise SharedStepError(f"invalid {kind} number {number!r}")
    injected = ctx.external_context.get("resource_factory")
    if injected:
        return injected(ctx.pc.REPO, kind, number)
    try:
        import shared_authority

        cls = shared_authority.ResourceIdentity
        enum = shared_authority.ResourceKind
        kind_value = getattr(enum, kind.upper(), kind.lower())
        return cls(ctx.pc.REPO, kind_value, number)
    except (ImportError, AttributeError, TypeError) as exc:
        raise SharedStepError("shared resource identity types are unavailable") from exc


def _number(ctx, selected=None):
    selected = selected or ctx.shared.selected or {}
    number = selected.get("number") if isinstance(selected, dict) else None
    if type(number) is int:
        return number
    if selected.get("kind") == "pr" and type(ctx.pr) is int:
        return ctx.pr
    return None


def _kind(ctx, selected=None):
    selected = selected or ctx.shared.selected or {}
    return selected.get("kind") if isinstance(selected, dict) else None


def _is_explicit_issue_request(ctx, selected=None):
    selected = selected or ctx.shared.selected or {}
    return bool(
        isinstance(selected, dict)
        and ctx.external_entry == "issue"
        and selected.get("kind") == "issue"
        and selected.get("requested") is True
    )


def _generation(snapshot):
    return getattr(getattr(snapshot, "record", None), "generation", None)


def _claim_lifecycle(snapshot):
    value = getattr(getattr(snapshot, "record", None), "lifecycle", None)
    return str(getattr(value, "value", value) or "").lower()


def _record_value(snapshot, name, default=None):
    return getattr(getattr(snapshot, "record", None), name, default)


def _is_stale(observation):
    if observation is None:
        return False
    for name in ("stale", "is_stale", "takeover_eligible"):
        value = getattr(observation, name, None)
        if isinstance(value, bool):
            return value
    ready_at = getattr(observation, "ready_at_monotonic", None)
    observed_at = getattr(observation, "last_observed_monotonic", None)
    if isinstance(ready_at, (int, float)) and isinstance(observed_at, (int, float)):
        return observed_at >= ready_at
    return False


def _run_identity(ctx):
    if identity := getattr(ctx.shared, "run_identity", None):
        return identity
    injected = ctx.external_context
    environment_id = injected.get("environment_id") or os.environ.get(
        "PR_CHAIN_ENVIRONMENT_ID"
    )
    if not environment_id:
        from shared_environments import installation_id

        environment_id = installation_id(ctx.pc.WORK)
    run_id = injected.get("run_id") or str(uuid.uuid4())
    ctx.shared.run_identity = (str(environment_id), str(run_id))
    return ctx.shared.run_identity


def checkpoint_config_version(manifest, *, with_checks=False, with_runner=False):
    """Fingerprint shared recovery policy independently of controller installation paths.

    with_checks gives the value v0.1.17 and earlier saved, which also counted the required check names.
    with_runner gives the value v0.1.20 and earlier saved, which also counted the local runner backend.
    """
    data = deepcopy(manifest)
    environments = data.get("environments")
    if isinstance(environments, dict):
        environments.pop("records", None)
    settings = data.setdefault("settings", {})
    pop_sections = ("paths", "board", "notify", "updates", "compute")
    if not with_runner:
        pop_sections = (*pop_sections, "runner")
    for section in pop_sections:
        settings.pop(section, None)
    for section, keys in {
        "repo": ("checkout", "python"),
        "agent": ("home",),
        "tools": ("gh",),
        "ui": ("playwright_browsers_path",),
    }.items():
        if section in settings:
            for key in keys:
                settings[section].pop(key, None)
            if not settings[section]:
                del settings[section]
    if "prompts" in data:
        # Prompt changes affect future work, not whether saved work can resume.
        # Record the templates currently loaded without requiring them to match
        # the set named by the checkpoint's original configuration.
        data["prompts"]["templates"] = {
            name: hashlib.sha256(path.read_bytes()).hexdigest()
            for name, path in config.SHARED_PROMPTS.items()
        }
        guide = config.CFG.field_guide
        if guide is not None:
            data["prompts"]["project_field_guide"] = hashlib.sha256(guide.read_bytes()).hexdigest()
    if manifest is config.SHARED_CONFIG:
        accounts = settings.setdefault("accounts", {})
        accounts["checks"] = list(config.CFG.checks)
        accounts["merger"] = config.CFG.merger
    accounts = settings.get("accounts")
    if isinstance(accounts, dict) and not with_checks:
        # Required checks are evaluated against the current CI configuration on resume;
        # renaming a check does not change the saved workflow state being restored.
        accounts.pop("checks", None)
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def _safe_saved_state(ctx):
    """Checkpoint only fields needed to resume; exclude logs, comments, paths and arbitrary bodies."""
    number = ctx.pr if type(ctx.pr) is int else ctx.shared.issue_number
    if type(number) is not int:
        return {}
    try:
        path = (
            ctx.pc.state_path(number)
            if ctx.shared.owner and ctx.shared.owner.kind == "pr"
            else ctx.pc.WORK / "issues" / str(number) / "STATE.json"
        )
        state = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError, TypeError) as exc:
        _passed_over(ctx, number, "saved work", exc)
        return {}
    if not _valid_saved_state(ctx, number, state):
        return {}
    keep = (
        "status",
        "limit_model",
        "head",
        "gate_head",
        "reviewer",
        "ci_wait",
        "ci_wait_at",
        "ci_settled",
        "ci_wait_round",
        "ci_wait_key",
        "ci_wait_long",
        "round",
        "reviewed_head",
        "last_verdict",
        "rest_total",
        "rests",
        "rest_until",
        "redesigns",
        "stuck_lifts",
        "stuck_head",
        "retries",
        "chain_label",
        "needs_person_config_version",
        "land_tries",
        "land_fixes",
        "gate_at",
        "gate_kind",
        "screenshot_head",
        "screenshot_evidence_sha256",
        "screenshot_verdict",
        "branch",
        "base",
        "pr",
        "posted",
        "budget",
    )
    return {key: state[key] for key in keep if key in state}


def _checkpoint_workflow_state(ctx):
    """Build portable resume data from the active graph and current public resource."""
    owner = ctx.shared.owner
    saved_state = _safe_saved_state(ctx)
    state = {
        "node": ctx.node,
        "counts": {
            str(key): int(value)
            for key, value in ctx.counts.items()
            if isinstance(key, str) and type(value) is int
        },
        "head": getattr(ctx, "head", None) or getattr(ctx, "first_head", None),
        "saved_state": saved_state,
    }
    if getattr(ctx, "end_status", None) == "MODEL-LIMIT":
        state["end_status"] = "MODEL-LIMIT"
    if owner is not None and owner.kind == "pr":
        stage_context = {}
        path_fields = {"vp", "fixed_in", "summary_vp", "ui_vp", "uvp", "gp"}
        pr_dir = Path(ctx.pc.WORK) / "prs" / str(owner.number)
        for name in (
            "verdict", "src", "extra", "class_note", "last_fix", "carried", "covered", "need_ui", "ui",
            "approved", "from_gate",
            "audited", "uv", "uhead", "ui_tag", "prev_key", "red_bad", "carry_old", "reviewer", "shot_head",
            "how", "vp", "fixed_in", "summary_vp", "ui_vp", "uvp", "gp",
        ):
            value = getattr(ctx, name, None)
            if name in path_fields:
                if value is None:
                    stage_context[name] = None
                    continue
                if not isinstance(value, (str, Path)):
                    continue
                path = Path(value)
                if not path.is_absolute():
                    path = pr_dir / path
                try:
                    relative = path.resolve().relative_to(pr_dir.resolve())
                except ValueError:
                    continue
                stage_context[name] = {"path": relative.as_posix()}
            elif value is None or type(value) in (str, bool, int, float):
                stage_context[name] = value
            elif isinstance(value, (dict, list)):
                try:
                    json.dumps(value, allow_nan=False)
                except (TypeError, ValueError):
                    continue
                stage_context[name] = value
        state["stage_context"] = stage_context
    gate_keys = (
        "gate_head",
        "gate_at",
        "gate_kind",
        "reviewer",
        "reviewed_head",
        "last_verdict",
        "ci_wait",
        "ci_wait_at",
        "ci_settled",
        "ci_wait_round",
        "ci_wait_key",
        "ci_wait_long",
        "screenshot_head",
        "screenshot_evidence_sha256",
        "screenshot_verdict",
    )
    evidence = {key: saved_state[key] for key in gate_keys if key in saved_state}
    if evidence:
        state["gate_evidence"] = evidence
    if owner is None:
        return state
    if owner.kind == "issue":
        issue = getattr(ctx.shared, "issue", None)
        if not isinstance(issue, dict):
            issue = {}
        labels = []
        for label in issue.get("labels") or []:
            name = label.get("name") if isinstance(label, dict) else label
            if isinstance(name, str):
                labels.append(name)
        state["issue"] = {
            key: value
            for key, value in {
                "number": owner.number,
                "title": issue.get("title"),
                "body": issue.get("body"),
                "state": issue.get("state"),
                "labels": labels,
                "branch": saved_state.get("branch"),
                "base": saved_state.get("base"),
                "pr": saved_state.get("pr"),
            }.items()
            if value is not None
        }
    elif owner.kind == "pr":
        info = getattr(ctx, "info", None) or getattr(ctx.shared, "pr", None)
        if not isinstance(info, dict):
            info = {}
        linked = info.get("linkedIssues") or info.get("issues") or []
        state["pull_request"] = {
            key: value
            for key, value in {
                "number": owner.number,
                "head": info.get("headRefOid") or state["head"],
                "branch": info.get("headRefName") or saved_state.get("branch"),
                "base": info.get("baseRefName") or saved_state.get("base"),
                "state": info.get("state"),
                "issues": [
                    item.get("number")
                    for item in linked
                    if isinstance(item, dict) and type(item.get("number")) is int
                ],
            }.items()
            if value is not None
        }
    return state


def _register_environment(ctx):
    if ctx.pc.DRY:
        return
    paths = getattr(config, "SHARED_PATHS", {})
    env_path = paths.get("environments") if isinstance(paths, dict) else None
    if not env_path:
        return
    from shared_environments import register

    authority = _authority(ctx)
    environment_id, _run_id = _run_identity(ctx)
    heartbeat_config = (
        ((ctx.shared.workflow or {}).get("parallel_services") or {}).get("heartbeat")
        or {}
    )
    heartbeat = float(heartbeat_config.get("interval_seconds", 900))
    missed = int(heartbeat_config.get("missed_before_stale", 3))
    register(
        authority.store,
        ctx.pc.REPO,
        environment_id,
        env_path,
        refresh_seconds=heartbeat,
        stale_after_seconds=heartbeat * missed,
        policy_sha256=checkpoint_config_version(ctx.shared.config),
    )


def _publisher(ctx, snapshot):
    injected = ctx.shared.publisher_factory
    if injected is not None:
        return injected(_authority(ctx), snapshot)
    try:
        from shared_publisher import Publisher
    except ImportError as exc:
        raise SharedStepError("controlled publisher is unavailable") from exc
    return Publisher(_authority(ctx), snapshot)


def _reconcile_pending_effect(ctx, snapshot):
    """Read and confirm a saved provider effect before a claim can be reused."""
    pending = _record_value(snapshot, "pending_effect") if snapshot is not None else None
    if not pending:
        return True
    authority = _authority(ctx)
    owner = getattr(ctx.shared, "owner", None)
    observer = _read_only_observer(ctx)
    own_run = None if observer else getattr(owner, "run_id", None)
    own = own_run is not None and own_run == _record_value(snapshot, "run_id")
    try:
        from shared_publisher import reconcile_pending_publication
        with authority.serialize_operation(snapshot) if own else nullcontext():
            if own:  # its request may have ended, or another run may have taken over, while this waited for the lock
                generation, snapshot = snapshot.record.generation, authority.read(snapshot.record.resource)
                if snapshot is None or (snapshot.record.generation, snapshot.record.run_id) != (generation, own_run):
                    return False
            if not reconcile_pending_publication(authority, snapshot, ctx.shared.config.get("github", {}),
                                                 resend=not observer, own_run=own_run):
                return False
        latest = authority.read(snapshot.record.resource)
        if latest is None or latest.record.generation != snapshot.record.generation:
            return False
        if owner is not None and owner.resource == latest.record.resource:
            owner.snapshot = latest
            owner.publisher = _publisher(ctx, latest)
        return True
    except Exception:  # noqa: BLE001 -- authority read and CAS failures must fail closed
        return False


def _activate(ctx, kind, number, snapshot):
    resource = getattr(getattr(snapshot, "record", None), "resource", None)
    if resource is None:
        resource = _resource(ctx, kind, number)
    owner = SimpleNamespace(
        authority=_authority(ctx),
        snapshot=snapshot,
        resource=resource,
        kind=kind,
        number=number,
        generation=_generation(snapshot),
        run_id=_record_value(snapshot, "run_id"),
        publisher=_publisher(ctx, snapshot),
        supervisor=None,
    )
    if not owner.generation or not owner.run_id:
        raise SharedStepError("claim snapshot has no generation or run identity")
    owner.last_progress_comment = time.monotonic()
    previous = ctx.shared.owner
    if previous is not None and (
        previous.generation != owner.generation or previous.resource != owner.resource
    ):
        previous.stopped = True
        if previous.supervisor is not None:
            previous.supervisor.release()
    ctx.shared.owner = owner
    ctx.shared.verified = True
    ctx.shared.issue_number = number if kind == "issue" else ctx.shared.issue_number
    ctx.shared.pr_number = number if kind == "pr" else ctx.shared.pr_number
    ctx.pr = number if kind == "pr" else ctx.pr
    setter = getattr(ctx.pc, "set_shared_owner", None)
    if callable(setter):
        setter(owner)
    _start_supervisor(ctx, owner)


def _visibility(ctx, owner, event_id, *, stage=None, message=None, fields=None):
    if owner.kind == "repository" or ctx.pc.DRY:
        return False
    try:
        from shared_publisher import PendingEffect
        from shared_visibility import Visibility
    except ImportError:
        return False
    github = ctx.shared.config.get("github", {})
    heartbeat = event_id.startswith("heartbeat:")
    if heartbeat:
        cadence = float(github.get("progress_update_interval_seconds", 900))
        now = time.monotonic()
        if now - getattr(owner, "last_progress_comment", 0) < cadence:
            if not any(key.endswith("_field_id") and value is not None for key, value in github.items()):
                return False
            message = None
    if message:
        message = ctx.pc.scrub(message)  # the reason of a stop can name a folder of this computer
    visibility = Visibility(owner.authority, owner.snapshot, github)
    try:
        try:
            visibility.event(event_id, stage=stage, message=message, fields=fields)
        except PendingEffect:  # one lost answer: asked again, the run first settles its open write (#906)
            visibility.event(event_id, stage=stage, message=message, fields=fields)
    except Limited as exc:
        # A BaseException: finish() and before_node() catch only Exception, so a pause here left the claim
        # WORKING with no heartbeat. The event is best-effort; the step that needs GitHub stops LIMITED (#513).
        ctx.pc.log(f"visibility event {event_id[:60]} skipped: {exc}")
        return False
    if heartbeat and message:
        owner.last_progress_comment = now
    return True


def _publish_checkpoint_from_worktree(ctx, owner, path, *, pinned_head=None):
    """Use one capture and authority publication path for live and final snapshots."""
    import shared_checkpoint

    settings = (
        ((ctx.shared.workflow or {}).get("parallel_services") or {}).get("checkpoint")
        or {}
    )
    ref = shared_checkpoint.checkpoint_ref_for(owner.resource, owner.generation, owner.run_id)
    expected = owner.authority.store.read_ref(ref)
    operation_id = (
        f"checkpoint:{owner.generation}:{ctx.node or 'selection'}:"
        f"{owner.snapshot.record.heartbeat_sequence}:{uuid.uuid4().hex}"
    )
    snapshot = shared_checkpoint.capture_checkpoint(
        path,
        repository=ctx.pc.REPO,
        generation=owner.generation,
        run_id=owner.run_id,
        resource=owner.resource,
        stage=str(ctx.node or "selection"),
        config_version=checkpoint_config_version(ctx.shared.config),
        workflow_state=_checkpoint_workflow_state(ctx),
        allow_untracked=settings.get("allow_untracked") or (),
        exclusions=settings.get("exclusions") or (),
        max_file_bytes=int(settings.get("max_file_bytes", 8 * 1024 * 1024)),
        max_total_bytes=int(settings.get("max_total_bytes", 64 * 1024 * 1024)),
        operation_id=operation_id,
    )
    if pinned_head is not None:
        if snapshot.base_oid != pinned_head:
            return SimpleNamespace(status="rejected", detail="final checkpoint parent differs from the PR head")
        _verify_final_pr_head(ctx, owner, pinned_head)
    result = shared_checkpoint.publish_checkpoint(
        owner.authority,
        owner.resource,
        snapshot,
        checkpoint_ref=ref,
        expected_checkpoint_oid=expected,
    )
    latest = owner.authority.read(owner.resource)
    if latest is not None and latest.record.generation == owner.generation:
        owner.snapshot = latest
        owner.publisher = _publisher(ctx, latest)
    if result.status == "confirmed":
        _visibility(
            ctx,
            owner,
            f"checkpoint:{operation_id}",  # no stage: the step set its label when it began, and an ended run has set its last one (#1055)
            message=f"confirmed checkpoint for {owner.kind} #{owner.number}",
        )
    return result


def _start_supervisor(ctx, owner):
    """Start generation-fenced liveness; checkpoint callbacks skip until a worker worktree exists."""
    if ctx.pc.DRY or owner.supervisor is not None:
        return
    try:
        import shared_checkpoint
    except ImportError:
        raise SharedStepError("shared worker supervisor is unavailable")
    services = (ctx.shared.workflow or {}).get("parallel_services") or {}
    heartbeat_interval = float(
        (services.get("heartbeat") or {}).get("interval_seconds", 900)
    )
    checkpoint_settings = services.get("checkpoint") or {}
    checkpoint_interval = float(checkpoint_settings.get("interval_seconds", 900))

    def heartbeat():
        if owner.supervisor is not None and owner.supervisor.stopped:
            return False
        owner.snapshot = owner.authority.heartbeat(
            owner.resource,
            owner.generation,
            owner.run_id,
            stage=str(ctx.node or "selection"),
        )
        owner.publisher = _publisher(ctx, owner.snapshot)
        _register_environment(ctx)
        seq = owner.snapshot.record.heartbeat_sequence
        _visibility(
            ctx,
            owner,
            f"heartbeat:{seq}",
            message=f"worker heartbeat {seq} on {owner.kind} #{owner.number}",
        )
        return True

    def checkpoint():
        if owner.kind == "repository":
            return SimpleNamespace(
                status="rejected",
                detail="repository ownership has no per-resource checkpoint",
            )
        path, _pid = _active_worker_observation(ctx, owner)
        if path is None or not Path(path).is_dir():
            return SimpleNamespace(status="rejected", detail="no active stage worktree")
        try:
            return _publish_checkpoint_from_worktree(ctx, owner, path)
        except Exception as exc:  # noqa: BLE001 -- Git and provider transports can raise arbitrary adapter errors
            ctx.pc.log(
                f"shared checkpoint for {owner.kind} #{owner.number} was not confirmed: {str(exc)[:160]}"
            )
            return SimpleNamespace(status="pending", detail=str(exc)[:160])

    def worker_alive():
        # This process holds the claim. An agent's exit is a normal stage end that the stage itself collects, so its pid
        # says nothing about ownership (it reads as dead just before the stage clears it).
        return not owner.stopped

    owner.stopped = False
    owner.supervisor = shared_checkpoint.WorkerSupervisor(
        heartbeat=heartbeat,
        checkpoint=checkpoint,
        heartbeat_interval=heartbeat_interval,
        checkpoint_interval=checkpoint_interval,
        worker_alive=worker_alive,
    ).start()
    if not owner.supervisor.ownership_verified:
        raise SharedStepError("initial shared heartbeat could not confirm ownership")
    _visibility(
        ctx,
        owner,
        "ownership-verified",
        stage="claim",
        message=f"verified shared ownership for {owner.kind} #{owner.number}",
    )


def _active_worker_observation(ctx, owner=None):
    if owner is not None and hasattr(owner, "active_worker"):
        lock = getattr(ctx.pc, "SHARED_ACTIVE_LOCK", None)
        if lock is None:
            return owner.active_worker
        with lock:
            return owner.active_worker
    active_worker = getattr(ctx.pc, "shared_active_worker", None)
    if callable(active_worker):
        return active_worker()
    return (
        getattr(ctx.pc, "SHARED_ACTIVE_WORKTREE", None),
        getattr(ctx.pc, "SHARED_ACTIVE_AGENT_PID", None),
    )


def _worker_is_active(ctx, owner=None):
    path, pid = _active_worker_observation(ctx, owner or getattr(ctx.shared, "owner", None))
    if path is not None and Path(path).is_dir():
        return True
    if pid is None:
        return False
    probe = getattr(ctx.pc, "pid_alive", None)
    return bool(probe(pid)) if callable(probe) else True


def _checkpoint_git(repo, *args):
    result = subprocess.run(
        ["git", "-C", str(repo), *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise SharedStepError(
            f"could not verify the pinned PR checkpoint: {(result.stderr or result.stdout).strip()[:180]}"
        )
    return result.stdout.strip()


def _verify_final_pr_head(ctx, owner, expected_head=None):
    if _worker_is_active(ctx, owner):
        raise SharedStepError("a stage worker is active during final checkpoint capture")
    if not owner.authority.verify(owner.resource, owner.generation, owner.run_id):
        raise SharedStepError("shared ownership is no longer current")
    info = ctx.pc.pr_info(owner.number, fresh=True)
    if not isinstance(info, dict) or info.get("state") != "OPEN" or not _targets_configured_base(ctx, info):
        raise SharedStepError("PR is not open on the configured base")
    branch = info.get("headRefName")
    branch_ref = _record_value(owner.snapshot, "owned_branch_ref")
    if not branch or not branch_ref or branch_ref != f"refs/heads/{branch}":
        raise SharedStepError("PR head branch does not match the owned branch")
    head = ctx.pc.branch_head(info)
    if (
        not isinstance(head, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", head)
        or info.get("headRefOid") not in (None, head)
        or (expected_head is not None and head != expected_head)
    ):
        raise SharedStepError("PR head changed or is unavailable")
    return info, head


def _own_write_is_finished(ctx, owner, seconds):
    """Wait until this run's heartbeat has GitHub's answer to its last write, then settle a write that stays open (#797)."""
    deadline = time.monotonic() + seconds
    supervisor = getattr(owner, "supervisor", None)
    thread = getattr(supervisor, "_thread", None)
    while True:
        ended = thread is None or not thread.is_alive()  # asked before the read: a write opened during it is not in the answer
        latest = owner.authority.read(owner.resource)
        if latest is None:
            return False
        if not latest.record.pending_effect:
            if ended:
                return True
        elif (latest.record.generation, latest.record.run_id) != (owner.generation, owner.run_id):
            return False  # another run's claim: its open write is not ours to wait for or to settle
        elif latest.record.pending_effect.get("kind") not in ("stage-comment", "stage-label", "issue-fields"):
            return False  # a merge or a pull request: this run sent it itself, so nobody finishes it while we wait
        if time.monotonic() >= deadline:
            return bool(latest.record.pending_effect) and _reconcile_pending_effect(ctx, latest)
        time.sleep(1)


def _final_parked_checkpoint(ctx, owner):
    """Capture a portable final snapshot when the normal stage worker has exited."""
    try:
        import shared_checkpoint

        if owner.supervisor is not None:
            supervisor = owner.supervisor
            if getattr(supervisor, "stopped", False) or getattr(supervisor, "ownership_lost", False):
                raise SharedStepError("shared ownership is not currently verified")
            verified = getattr(supervisor, "ownership_verified", None)
            thread = getattr(supervisor, "_thread", None)
            if verified is False and (thread is None or not thread.is_alive()):
                raise SharedStepError("shared ownership is not currently verified")
            stop = getattr(supervisor, "stop", None)
            if callable(stop):
                stop(timeout=0)
            else:
                supervisor.assert_owned()
        info, head = _verify_final_pr_head(ctx, owner)
        ctx.info = info
        workflow_head = _checkpoint_workflow_state(ctx).get("head")
        if workflow_head != head:
            raise SharedStepError("final workflow state is not pinned to the current PR head")
        fetch = getattr(ctx.pc, "fetch", None)
        if callable(fetch):
            fetch(info)
        repo = Path(owner.authority.store.repo_path).resolve()
        _checkpoint_git(repo, "cat-file", "-e", f"{head}^{{commit}}")

        if not _own_write_is_finished(ctx, owner, shared_checkpoint.OWNERSHIP_WAIT):
            raise SharedStepError("claim is missing or has an unresolved provider effect")
        try:
            previous = _read_remote_checkpoint(ctx, owner.resource)
        except shared_checkpoint.CheckpointConfigurationMismatch as exc:
            resource = owner.resource
            ctx.why = (
                f"cannot resume {resource.kind.value} #{resource.number}: {exc}"
            )
            ctx.pc.log(ctx.why)
            if not _read_only_observer(ctx):
                writer = getattr(
                    ctx.pc,
                    "issue_set" if resource.kind.value == "issue" else "set_state",
                    None,
                )
                if callable(writer):
                    writer(resource.number, why=ctx.why)
            return SimpleNamespace(status="rejected", detail=str(exc)[:160])
        manifest = previous.manifest if previous is not None else None
        restore_oid = None
        if manifest is not None:
            base = manifest["base_oid"]
            base_tree = _checkpoint_git(repo, "rev-parse", f"{base}^{{tree}}")
            dirty = manifest["staged_tree_oid"] != base_tree or manifest["working_tree_oid"] != base_tree
            if base == head and dirty:
                restore_oid = previous.claim_snapshot.record.checkpoint_oid
            elif base != head:
                ancestor = subprocess.run(
                    ["git", "-C", str(repo), "merge-base", "--is-ancestor", base, head],
                    check=False,
                    capture_output=True,
                )
                if ancestor.returncode == 1:
                    merge_base = subprocess.run(
                        ["git", "-C", str(repo), "merge-base", base, head],
                        check=False,
                        capture_output=True,
                    )
                    if merge_base.returncode == 0:
                        commits = _checkpoint_git(
                            repo, "log", "--format=%H %s", f"{head}..{base}"
                        )
                    elif merge_base.returncode == 1:
                        commits = _checkpoint_git(
                            repo, "rev-list", base, "--not", head
                        )
                    else:
                        raise SharedStepError(
                            "prior checkpoint cannot be advanced to the current PR head"
                        )
                    log = getattr(ctx.pc, "log", None)
                    if not commits or not callable(log):
                        raise SharedStepError(
                            "diverged prior checkpoint cannot be logged before replacement"
                        )
                    log(
                        "final parked checkpoint replacing divergent checkpoint; "
                        "old-only commits: "
                        + commits
                    )
                elif ancestor.returncode:
                    raise SharedStepError("prior checkpoint cannot be advanced to the current PR head")

        with tempfile.TemporaryDirectory(prefix="pr-chain-final-checkpoint-") as temporary:
            worktree = Path(temporary) / "head"
            try:
                if restore_oid:
                    checkpoint_settings = (
                        ((ctx.shared.workflow or {}).get("parallel_services") or {}).get("checkpoint")
                        or {}
                    )
                    shared_checkpoint.restore_checkpoint(
                        repo,
                        restore_oid,
                        worktree,
                        repository=ctx.pc.REPO,
                        resource=owner.resource,
                        generation=manifest["generation"],
                        run_id=manifest["run_id"],
                        exclusions=checkpoint_settings.get("exclusions") or (),
                        max_file_bytes=int(checkpoint_settings.get("max_file_bytes", 8 * 1024 * 1024)),
                        max_total_bytes=int(checkpoint_settings.get("max_total_bytes", 64 * 1024 * 1024)),
                    )
                else:
                    subprocess.run(
                        ["git", "-C", str(repo), "worktree", "add", "--quiet", "--detach", str(worktree), head],
                        check=True,
                        capture_output=True,
                    )
                if _checkpoint_git(worktree, "rev-parse", "HEAD^{commit}") != head:
                    raise SharedStepError("temporary worktree is not at the current PR head")
                return _publish_checkpoint_from_worktree(ctx, owner, worktree, pinned_head=head)
            finally:
                removed = subprocess.run(
                    ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
                    check=False,
                    capture_output=True,
                )
                if removed.returncode:
                    shutil.rmtree(worktree, ignore_errors=True)
                    subprocess.run(
                        ["git", "-C", str(repo), "worktree", "prune", "--expire", "now"],
                        check=False,
                        capture_output=True,
                    )
    except Exception as exc:  # noqa: BLE001 -- cleanup can fail through either Git or filesystem adapters
        return SimpleNamespace(status="rejected", detail=str(exc)[:160])


def _deactivate(ctx):
    owner = ctx.shared.owner
    if owner is not None:
        owner.stopped = True
    supervisor = getattr(owner, "supervisor", None) if owner else None
    if supervisor is not None:
        supervisor.release()
    ctx.shared.owner = None
    ctx.shared.verified = False
    setter = getattr(ctx.pc, "set_shared_owner", None)
    if callable(setter):
        setter(None)


def _approved_landing(ctx, snapshot, number):
    """Whether only the landing is left: a person approved this exact head after its screenshots (#835).

    A moved head needs a review again, and READY needs its audit first, so neither passes. Unreadable is never approved.
    """
    try:
        state = _local_save(ctx, number)
        if state is None:
            return False
        if not state:  # another computer parked it: only the shared save knows
            remote = _read_remote_checkpoint(ctx, snapshot.record.resource)
            workflow_state = remote.manifest.get("workflow_state") if remote else None
            if workflow_state is None:
                workflow_state = {}
            if not isinstance(workflow_state, dict):
                return _passed_over(
                    ctx, number, "saved work", TypeError("checkpoint workflow state is not an object")
                )
            state = workflow_state.get("saved_state")
            if state is None:
                state = {}
            if not _valid_saved_state(ctx, number, state):
                return False
        landing = state.get("status") in ("AWAIT-HUMAN", "LAND-STOPPED") or (
            state.get("status") == "WAITING-CI" and state.get("ci_wait") != "review")
        return bool(
            landing
            and state.get("gate_at")
            and state.get("gate_head")
            and state["gate_head"] == ctx.pc.branch_head(ctx.pc.pr_info(number, fresh=True))
            and ctx.pc.human_signal(number, state)[0] == "approved"
        )
    except Exception as exc:  # noqa: BLE001 -- an unreadable save or approval gives no extra place
        ctx.pc.log(f"#{number} gets no place beyond the limit, its approval could not be read: {str(exc)[:140]}")
        return False


def _verify(ctx, kind, *, delay=True):
    snapshot = ctx.shared.issue_snapshot if kind == "issue" else ctx.shared.pr_snapshot
    number = ctx.shared.issue_number if kind == "issue" else ctx.shared.pr_number
    if snapshot is None or number is None:
        return False
    if getattr(ctx.pc, "DRY", False):
        _activate(ctx, kind, number, snapshot)
        return True
    authority = _authority(ctx)
    generation = _generation(snapshot)
    run_id = _record_value(snapshot, "run_id")
    try:
        if delay and hasattr(authority, "verify_after_delay"):
            wait = ctx.shared.verification_delay
            if wait is None:
                wait = _settings(ctx).get("verification_delay_seconds")
            kwargs = {} if wait is None else {"delay_seconds": wait}
            ok = authority.verify_after_delay(
                snapshot.record.resource, generation, run_id, **kwargs
            )
        else:
            ok = authority.verify(snapshot.record.resource, generation, run_id)
    except Exception as exc:  # noqa: BLE001 -- an unreadable authority is never interpreted as an empty claim
        ctx.why = f"ownership verification failed: {str(exc)[:160]}"
        return None
    if ok:
        if not ctx.pc.DRY:
            counted = {}
            try:
                import shared_capacity

                limit_focus = ctx.limits.get("prs_at_once", ctx.pc.LIM.get("prs_at_once", float("inf")))
                limit_open = ctx.limits.get("max_open_prs", ctx.pc.LIM.get("max_open_prs", float("inf")))

                branches = {}

                def open_chain_prs():
                    branches.update(
                        (row["number"], row.get("headRefName") or "")
                        for row in _open_prs(ctx, links=False)
                        if type(row.get("number")) is int
                        and ctx.pc.is_our_author((row.get("author") or {}).get("login"))
                    )
                    return set(branches)

                def on_hold_list(pr):
                    try:
                        numbered, prefixes = ctx.pc.excluded(), ctx.pc.excluded_branches()
                    except (OSError, UnicodeError):
                        return False  # an unreadable list frees nothing: count as before
                    return pr in numbered or any(branches.get(pr, "").startswith(p) for p in prefixes)

                reserve = partial(
                    shared_capacity.reserve,
                    authority,
                    snapshot,
                    max_focus=limit_focus,
                    max_open_prs=limit_open,
                    open_pr_count=open_chain_prs,
                    held=on_hold_list,
                    report=counted,
                )
                capacity = reserve()
                if not capacity and kind == "pr" and _approved_landing(ctx, snapshot, number):
                    ctx.pc.log(f"#{number} every place is taken, but a person approved this head: its landing goes on without one")
                    capacity = ctx.shared.over_limit = reserve(over_limit=True)
                for released_kind, released_number in counted.get("released", ()):
                    place_log.note(
                        ctx.pc,
                        released_kind,
                        released_number,
                        place_log.GAVE_BACK,
                        "the PR is no longer counted as an open chain PR while waiting for CI checks",
                        report=counted,
                    )
                for held_kind, held_number in counted.get("on_hold", ()):
                    place_log.note(ctx.pc, held_kind, held_number, place_log.GAVE_BACK,
                                   "it is on the hold list and only waits for CI checks", report=counted)
            except Exception as exc:  # noqa: BLE001 -- capacity needs confirmed authority and GitHub reads
                ctx.why = f"repository capacity could not be verified: {str(exc)[:150]}"
                for released_kind, released_number in counted.get("released", ()):
                    place_log.note(
                        ctx.pc,
                        released_kind,
                        released_number,
                        place_log.GAVE_BACK,
                        "the PR is no longer counted as an open chain PR while waiting for CI checks",
                        report=counted,
                    )
                place_log.note(
                    ctx.pc,
                    kind,
                    number,
                    place_log.UNCONFIRMED,
                    f"the capacity reservation could not be confirmed: {str(exc)[:150]}",
                )
                return None
            if not capacity:
                place_log.note(ctx.pc, kind, number, place_log.REFUSED, counted.get("full") or "all places are taken",
                               report=counted)
                if ctx.shared.handoff:
                    ctx.why = "PR capacity is full during issue-to-PR handoff; preserving both claims for recovery"
                    return "handoff_capacity"
                try:
                    authority.release(
                        snapshot.record.resource,
                        generation,
                        run_id,
                        stage="capacity-full",
                    )
                except Exception as exc:  # noqa: BLE001 -- failed release leaves capacity ownership uncertain
                    ctx.why = f"capacity was full and the fresh claim could not be released: {str(exc)[:140]}"
                    return None
                resource_name = "PR" if kind == "pr" else "issue"
                ctx.why = (
                    f"{resource_name} #{number}: repository capacity is full; "
                    "the claim was released for a later scheduler lap"
                )
                return "capacity_full"
            place_log.note(ctx.pc, kind, number, place_log.TOOK, "a run started work on it", report=counted)
        _activate(ctx, kind, number, snapshot)
        return True
    return False


def _checkpoint_state_path(ctx, resource):
    kind = resource.kind.value
    number = resource.number
    work = getattr(ctx.pc, "WORK", None)
    if work is None:
        return None
    folder = "prs" if kind == "pr" else "issues"
    return Path(work) / folder / str(number) / "STATE.json"


def _read_remote_checkpoint(ctx, resource):
    import shared_checkpoint

    settings = (ctx.shared.workflow or {}).get("parallel_services", {}).get("checkpoint", {})
    # The saved configuration version is a record, never a gate: a model or settings change must not strand saved work (#613).
    # Identity, digest and content checks still apply, and the current settings govern everything that runs after the resume.
    return shared_checkpoint.read_checkpoint_manifest_for_resource(
        _authority(ctx), resource,
        exclusions=settings.get("exclusions") or (),
        max_file_bytes=int(settings.get("max_file_bytes", 8 * 1024 * 1024)),
        max_total_bytes=int(settings.get("max_total_bytes", 64 * 1024 * 1024)),
    )


def _is_handoff_retry_park(snapshot):
    resource = getattr(getattr(snapshot, "record", None), "resource", None)
    kind = getattr(getattr(resource, "kind", None), "value", None)
    return bool(
        kind == "issue"
        and _claim_lifecycle(snapshot) == "waiting"
        and _record_value(snapshot, "wake_condition") == "status:RECOVERY-RETRY"
        and _record_value(snapshot, "stage") == "shared_handoff"
        and _record_value(snapshot, "pending_effect") is None
        and _record_value(snapshot, "handoff_status") is None
        and _record_value(snapshot, "handoff_operation_id") is None
        and _record_value(snapshot, "handoff_resource") is None
        and _record_value(snapshot, "checkpoint_oid")
    )


def _confirmed_waiting_revision(ctx, snapshot, condition, *, require_checkpoint):
    """Re-read one exact parked revision and validate any checkpoint it points to."""
    current = _authority(ctx).read(snapshot.record.resource)
    if (
        current is None
        or current.oid != snapshot.oid
        or current.record.resource != snapshot.record.resource
        or _generation(current) != _generation(snapshot)
        or _claim_lifecycle(current) != "waiting"
        or _record_value(current, "wake_condition") != condition
        or _record_value(current, "pending_effect") is not None
    ):
        return None, None
    remote = None
    if _record_value(current, "checkpoint_oid"):
        import shared_checkpoint

        try:
            remote = _read_remote_checkpoint(ctx, current.record.resource)
        except shared_checkpoint.CheckpointConfigurationMismatch as exc:
            resource = current.record.resource
            ctx.why = (
                f"cannot resume {resource.kind.value} #{resource.number}: {exc}"
            )
            log = getattr(ctx.pc, "log", None)
            if callable(log):
                log(ctx.why)
            if not _read_only_observer(ctx):
                writer = getattr(
                    ctx.pc,
                    "issue_set" if resource.kind.value == "issue" else "set_state",
                    None,
                )
                if callable(writer):
                    writer(resource.number, why=ctx.why)
            raise
        if (
            remote is None
            or remote.claim_snapshot.oid != current.oid
            or remote.claim_snapshot.record.resource != current.record.resource
            or _claim_lifecycle(remote.claim_snapshot) != "waiting"
            or _record_value(remote.claim_snapshot, "wake_condition") != condition
            or _record_value(remote.claim_snapshot, "pending_effect") is not None
        ):
            return None, None
    elif require_checkpoint:
        return None, None
    return current, remote


def _confirmed_handoff_retry(ctx, snapshot, *, automatic):
    """Validate a parked handoff plus its exact existing open PR before waking the issue."""
    if not _is_handoff_retry_park(snapshot):
        return None
    number = snapshot.record.resource.number
    if type(number) is not int or ctx.pc.STOPFILE.exists() or ctx.pc.NO_BUILD.exists():
        return None
    try:
        current, remote = _confirmed_waiting_revision(
            ctx, snapshot, "status:RECOVERY-RETRY", require_checkpoint=True
        )
        if current is None or remote is None:
            return None
        workflow_state = remote.manifest.get("workflow_state") or {}
        issue_state = workflow_state.get("issue") if isinstance(workflow_state, dict) else None
        if not isinstance(issue_state, dict) or issue_state.get("number") != number:
            return None
        saved_state = workflow_state.get("saved_state") or {}
        saved_branch = issue_state.get("branch") or (
            saved_state.get("branch") if isinstance(saved_state, dict) else None
        )
        bound_ref = _record_value(current, "owned_branch_ref")
        if not isinstance(bound_ref, str) or not bound_ref.startswith("refs/heads/"):
            return None
        if any(
            getattr(getattr(link, "kind", None), "value", None) == "pr"
            for link in _record_value(current, "linked_resources", ())
        ):
            return None
        if saved_branch and saved_branch != bound_ref.removeprefix("refs/heads/"):
            return None

        # Recheck operator controls at wake time. The explicit command keeps
        # legacy eligibility semantics but still honors blocked labels; auto
        # selection also requires the configured labels and assignment policy.
        issue = ctx.pc.gh_json(
            "issue", "view", str(number), "-R", ctx.pc.REPO,
            "--json", "number,title,body,state,labels,assignees",
        )
        if issue.get("state") != "OPEN":
            return None
        if issue.get("number") != number:
            return None
        policy = _settings(ctx, "shared_pick_issue")
        names = _label_names(issue)
        blocked = set(policy.get("blocked_labels", getattr(ctx.pc, "BLOCK_LABELS", ())))
        if names & blocked:
            return None
        if automatic:
            eligible = set(policy.get("eligible_labels", ["bug", "status/ready-for-agent", "status/accepted"]))
            if not names & eligible or (policy.get("exclude_assigned", True) and issue.get("assignees")):
                return None
            excluded = ctx.pc.excluded_issues() if policy.get("respect_excluded_issues", True) else {}
            if number in excluded:
                return None
            reason = ctx.pc.local_issue_work(
                number,
                ctx.pc.build_history(),
                skip_failed=False,
                respect_cooldown=policy.get("respect_build_error_cooldown", True),
            )
            if reason:
                return None

        find_pr = getattr(ctx.pc, "shared_existing_issue_pr", None)
        if not callable(find_pr):
            return None
        pr = find_pr(number)
        pr_number = pr.get("number") if isinstance(pr, dict) else None
        if type(pr_number) is not int:
            return None
        if automatic and not _pr_is_candidate(ctx, pr):
            return None
        pr_resource = _resource(ctx, "pr", pr_number)
        pr_claim = _authority(ctx).read(pr_resource)
        if pr_claim is not None:
            lifecycle = _claim_lifecycle(pr_claim)
            if (
                pr_claim.record.resource != pr_resource
                or _record_value(pr_claim, "pending_effect") is not None
                or lifecycle not in ("claimed", "working", "released")
                or _record_value(pr_claim, "handoff_status") is not None
                or _record_value(pr_claim, "handoff_operation_id") is not None
                or _record_value(pr_claim, "handoff_resource") is not None
            ):
                return None
        return {"snapshot": current, "checkpoint": remote, "pr": pr}
    except Exception as exc:  # noqa: BLE001 -- resume requires complete authority and checkpoint evidence
        return _passed_over(ctx, snapshot.record.resource.number, "handoff", exc) or None


def _can_restore_claim(ctx, snapshot):
    if not _record_value(snapshot, "checkpoint_oid"):
        return True
    import shared_checkpoint
    try:
        remote = _read_remote_checkpoint(ctx, snapshot.record.resource)
    except shared_checkpoint.CheckpointConfigurationMismatch as exc:
        ctx.why = f"cannot resume {snapshot.record.resource.kind.value} #{snapshot.record.resource.number}: {exc}"
        ctx.pc.log(ctx.why)
        if not _read_only_observer(ctx):
            kind = snapshot.record.resource.kind.value
            writer = getattr(ctx.pc, "issue_set" if kind == "issue" else "set_state", None)
            if callable(writer):
                writer(snapshot.record.resource.number, why=ctx.why)
        return False
    except (shared_checkpoint.CheckpointError, RefStoreError) as exc:
        ctx.why = f"cannot resume {snapshot.record.resource.kind.value} #{snapshot.record.resource.number}: {exc}"
        ctx.pc.log(ctx.why)
        return False
    if remote is None:
        if (
            snapshot.record.resource.kind.value == "pr"
            and all(
                _record_value(snapshot, field)
                for field in ("checkpoint_ref", "checkpoint_oid", "checkpoint_operation_id")
            )
        ):
            try:
                info = ctx.pc.pr_info(snapshot.record.resource.number, fresh=True)
            except Exception as exc:  # noqa: BLE001 -- an unreadable PR cannot confirm a fresh run
                return _passed_over(
                    ctx, snapshot.record.resource.number, "pull request state", exc
                )
            return isinstance(info, dict) and info.get("state") == "OPEN"
        return False
    if remote.claim_snapshot.oid != snapshot.oid:
        return False
    _clear_checkpoint_mismatch_reason(ctx, snapshot.record.resource)
    if isinstance(getattr(ctx, "why", None), str) and "checkpoint configuration version does not match" in ctx.why:
        ctx.why = ""
    return True


def _clear_checkpoint_mismatch_reason(ctx, resource):
    if _read_only_observer(ctx):
        return
    path = _checkpoint_state_path(ctx, resource)
    if path is None:
        return
    try:
        state = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return
    why = state.get("why") if isinstance(state, dict) else None
    if not isinstance(why, str) or "checkpoint configuration version does not match" not in why:
        return
    kind = resource.kind.value
    writer = getattr(ctx.pc, "issue_set" if kind == "issue" else "set_state", None)
    if callable(writer):
        writer(resource.number, why="")


def _read_only_observer(ctx):
    return bool(
        getattr(ctx.pc, "DRY", False)
        or (getattr(ctx, "external_context", None) or {}).get("preview")
    )


def _read_authoritative_claim(ctx, authority, resource):
    try:
        return authority.read(resource)
    except Exception:
        if not _read_only_observer(ctx):
            authority.interrupt_observations(resource)
        raise


def _read_candidate_claim(ctx, kind, number):
    authority = _authority(ctx)
    resource = _resource(ctx, kind, number)
    snapshot = _read_authoritative_claim(ctx, authority, resource)
    if snapshot is None:
        return "ready", None, resource
    lifecycle = _claim_lifecycle(snapshot)
    if lifecycle == "released":
        if not _can_restore_claim(ctx, snapshot):
            return ("unrestorable" if kind == "issue" else "unavailable"), snapshot, resource
        return "ready", snapshot, resource
    if lifecycle == "waiting":
        if kind == "pr":
            return "ready", snapshot, resource
        condition = _record_value(snapshot, "wake_condition") or ""
        cooldown = re.fullmatch(r"build-error-until:([1-9][0-9]*)", condition)
        if cooldown:
            return ("ready" if time.time() >= int(cooldown.group(1)) else "unavailable"), snapshot, resource
        match = re.fullmatch(r"preflight-pr:([1-9][0-9]*)", condition)
        if match:
            pr = ctx.pc.pr_info(int(match.group(1)), fresh=True)
            return ("ready" if pr.get("state") in ("CLOSED", "MERGED") else "unavailable"), snapshot, resource
        if (
            kind == "issue" and _record_value(snapshot, "wake_condition") == "status:BUILD-FAILED"
            and (_is_explicit_issue_request(
                ctx, {"kind": "issue", "number": number, "requested": True}
            ) or ctx.pc.local_issue_reconsiderable(number))
        ):
            return "ready", snapshot, resource
        if _is_handoff_retry_park(snapshot):
            return "handoff_retry", snapshot, resource
        if _limit_park(ctx, snapshot):
            return "ready", snapshot, resource
        return "unavailable", snapshot, resource
    if lifecycle in ("complete", "transferring"):
        return "unavailable", snapshot, resource
    if _record_value(snapshot, "pending_effect"):
        if ctx.external_context.get("preview") or not _reconcile_pending_effect(ctx, snapshot):
            return "unavailable", snapshot, resource
        snapshot = _read_authoritative_claim(ctx, authority, resource)
        if snapshot is None:
            raise SharedStepError("claim disappeared during pending-operation reconciliation")
    if lifecycle in ("active", "claimed", "working", "running", "stale"):
        # The board preview and dry-run are inspections. They must not advance
        # a persisted observation clock that can later authorize takeover.
        if _read_only_observer(ctx):
            return "unavailable", snapshot, resource
        observation = authority.observe_staleness(resource)
        if _is_stale(observation):
            if not _can_restore_claim(ctx, snapshot):
                return ("unrestorable" if kind == "issue" else "unavailable"), snapshot, resource
            ctx.shared.stale_observation = observation
            return "stale", snapshot, resource
        return "unavailable", snapshot, resource
    return "unresolved", snapshot, resource


def _open_prs(ctx, *, links=True, files=False):
    # Shared selection must inspect current heads and links, so it deliberately bypasses the normal list TTL.
    return ctx.pc.gh_client().prs(
        state="open", max_pages=1000, files=files, links=links, fresh_links=links, max_age=0
    )


def _open_issues(ctx):
    return ctx.pc.gh_client().issues(state="open", max_pages=1000, max_age=0)


def _native_dependency_counts(ctx):
    client = ctx.pc.gh_client()
    read = getattr(client, "issue_dependency_counts", None)
    if not callable(read):
        raise SharedStepError("GitHub client cannot read native issue dependency state")
    counts = read(max_pages=1000, max_age=0)
    if not isinstance(counts, dict):
        raise SharedStepError("GitHub returned an invalid native issue dependency map")
    return counts


def _open_native_blocker_count(counts, number):
    count = counts.get(number)
    if type(count) is not int or count < 0:
        raise SharedStepError(f"open issue #{number} has no verified native dependency count")
    return count


def _dependency_read_failure(ctx, number, exc):
    ctx.pc.log(f"issue #{number} native dependency read failed; it will retry on the next selection: {str(exc)[:140]}")


def _targets_configured_base(ctx, pr):
    return pr.get("baseRefName") == ctx.pc.CFG.branch and pr.get("isCrossRepository") is False


def _stacked_state(ctx, pr, *, fresh=False):
    """(why a stacked pull request stays parked or None, the merged pull request that owned its base or None)."""
    branch, base = ctx.pc.CFG.branch, pr.get("baseRefName")
    if base == branch:
        return None, None
    read = getattr(ctx.pc, "base_branch_prs", None)
    try:
        owners = [
            row for row in (read(base, fresh=fresh) if callable(read) and base else []) if isinstance(row, dict)
        ]
    except (RuntimeError, OSError, ValueError) as exc:  # an unread base is never taken for a merged one
        return f"stacked on {base}: its pull request could not be read ({str(exc)[:80]})", None
    for row in owners:
        if row.get("state") == "OPEN":
            return f"stacked on {base}: waits for #{row.get('number')} to merge", None
    if owners:
        owner = max(owners, key=lambda row: row.get("number", 0))
        if owner.get("state") == "MERGED" and owner.get("baseRefName") == branch:
            head_oid = owner.get("headRefOid")
            read_branch = getattr(ctx.pc, "gh_json", None)
            repo = getattr(ctx.pc, "REPO", None)
            if not isinstance(head_oid, str) or not callable(read_branch) or not repo:
                return f"stacked on {base}: its merged owner could not be confirmed; a person sets the base", None
            from urllib.parse import quote

            try:
                branch_row = read_branch("api", f"repos/{repo}/branches/{quote(base, safe='')}")
            except (RuntimeError, OSError, ValueError) as exc:
                return f"stacked on {base}: its branch could not be read after #{owner.get('number')} merged ({str(exc)[:80]})", None
            current_head = (branch_row.get("commit") or {}).get("sha") if isinstance(branch_row, dict) else None
            if current_head != head_oid:
                return f"stacked on {base}: its head changed after #{owner.get('number')} merged; a person sets the base", None
            return None, owner.get("number")
        return f"stacked on {base}: #{owner.get('number')} did not merge into {branch}; a person sets the base", None
    return f"stacked on {base}: no pull request owns that branch; a person sets the base", None


def _stacked_reason(ctx, pr):
    """None when the pull request targets the configured base, or the pull request that owned its base branch merged
    there (#764: parking had no end, so such a pull request was never taken up); else why it stays parked."""
    return _stacked_state(ctx, pr)[0]


def _retarget_stacked(ctx, number, info):
    """Under this run's claim, move a stacked pull request to the configured base once the pull request that owned
    its base branch merged there. GitHub does it only when the merged branch is deleted (#764). True when moved."""
    pc = ctx.pc
    branch, base = pc.CFG.branch, info.get("baseRefName")
    if info.get("isCrossRepository") is not False or base == branch:
        return False
    reason, merged = _stacked_state(ctx, info, fresh=True)
    if reason or merged is None:
        return False
    try:
        moved = pc.move_pr_base(number)
        refused = (moved.stderr or moved.stdout or "").strip() if moved.returncode else None
    except RuntimeError as exc:  # the publisher could not confirm it; the next run tries again
        refused = str(exc)
    if refused is not None:
        pc.log(f"PR #{number}: base stays {base}: the move to {branch} was not confirmed: {refused[:140]}")
        return False
    pc.log(f"PR #{number}: base moved from {base} to {branch}: #{merged}, which owned {base}, merged")
    return True


def _missing_capability_reason(reason):
    if not isinstance(reason, str):
        return False
    reason = " ".join(reason.casefold().split())
    names_capability = re.search(
        r"\b(?:config(?:uration)?|capabilit(?:y|ies)|runner|model|agent|provider|runtime|command|tool|role|credential|token)\b",
        reason,
    )
    names_missing = re.search(
        r"\b(?:missing|unavailable|unconfigured|not configured|not set up|not available)\b"
        r"|\bno\b.{0,160}\b(?:configured|set up|available)\b"
        r"|\brequires? (?:a|an) configured\b",
        reason,
    )
    return bool(names_capability and names_missing)


def _needs_person_configuration_version(ctx):
    manifest = getattr(ctx.shared, "config", {})
    try:
        shared_config = checkpoint_config_version(
            manifest, with_checks=True, with_runner=True
        )
    except (AttributeError, KeyError, TypeError, ValueError, SharedStepError):
        shared_config = hashlib.sha256(
            json.dumps(manifest, sort_keys=True, default=str).encode()
        ).hexdigest()
    arguments = getattr(ctx, "a", None)
    models = {
        name: value
        for name, value in vars(arguments).items()
        if name.endswith("_model")
    } if arguments is not None and hasattr(arguments, "__dict__") else {}
    model_files = {}
    for name in ("MODELS_FILE", "PROVIDERS_FILE", "COMMANDS_FILE"):
        path = getattr(ctx.pc, name, None)
        if path is None:
            continue
        try:
            model_files[name] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        except (OSError, TypeError, ValueError):
            model_files[name] = None
    try:
        from shared_worker import _MODEL_AUTH_ENV
    except ImportError:
        _MODEL_AUTH_ENV = ()
    local_config = getattr(ctx.pc, "CFG", None)
    agent_env = getattr(local_config, "agent_env", {})
    if not isinstance(agent_env, dict):
        agent_env = {}
    allowlist = getattr(local_config, "env_allowlist", None)
    allowed_env = set(agent_env)
    if allowlist is not None:
        allowed_env.update(allowlist)
    credential_environment = {}
    for name in sorted(_MODEL_AUTH_ENV):
        credential = agent_env[name] if name in agent_env else os.environ.get(name)
        credential_environment[name] = (
            name in allowed_env,
            bool(credential),
            hashlib.sha256(str(credential).encode()).hexdigest() if credential else "",
        )
    try:
        from pr_chain_kit import __version__
    except (ImportError, AttributeError):
        __version__ = ""
    payload = json.dumps(
        {
            "shared_config": shared_config,
            "models": models,
            "model_files": model_files,
            "credential_environment": credential_environment,
            "chain_version": __version__,
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _is_configuration_park(ctx, state, reason=None):
    if state.get("status") != "NEEDS-PERSON" or not _missing_capability_reason(
        reason or state.get("why")
    ):
        return False
    saved_version = state.get("needs_person_config_version")
    return not isinstance(saved_version, str) or saved_version != _needs_person_configuration_version(ctx)


def _cap_has_room(ctx, number):
    """A cap park is released only by a readable, non-empty ledger that shows runs under the cap (#640)."""
    try:
        if ctx.pc.LEDGER.stat().st_size == 0:
            return False
        count = ctx.pc.agent_run_count(number)
        return 0 < count < ctx.pc.agent_run_cap(number)
    except (Exception, SystemExit):  # noqa: BLE001 -- a missing, empty or unreadable ledger is not a release
        return False


def _person_park(ctx, number, snapshot):
    """(reason, epoch seconds) of the NEEDS-PERSON park this PR is in, or None (#640).

    A waiting claim names its park. NEEDS-PERSON is a stopped end, so most parks have a released claim; the ledger's
    latest end row names those, and only when it ended the claim's own generation: another host may have run the PR
    since. With no claim at all, only a run from before shared claims counts ("end", not "shared-end")."""
    lifecycle = "released" if snapshot is None else _claim_lifecycle(snapshot)
    if lifecycle == "released":
        read_end = getattr(ctx.pc, "last_end", None)
        if not callable(read_end):
            return None
        end = read_end(number)
        if snapshot is None:
            ours = end.get("stage") == "end"
        else:
            generation = _record_value(snapshot, "generation")
            # A capacity reservation can claim a new generation without doing work or replacing the prior park.
            ours = (
                _record_value(snapshot, "stage") == "capacity-full"
                or (bool(generation) and end.get("generation") == generation)
            )
        return (str(end.get("why") or ""), end["at"]) if ours and end.get("status") == "NEEDS-PERSON" else None
    if lifecycle != "waiting":
        return None
    wake_ms = _record_value(snapshot, "wake_updated_at_utc_ms")
    condition = (_record_value(snapshot, "wake_condition") or "").removeprefix("status:")
    if condition != "NEEDS-PERSON":
        return None
    if type(wake_ms) is not int:
        # Older shared parks omitted the wake time; their claim commit is the shared park boundary.
        try:
            oid = getattr(snapshot, "oid", None)
            commit_time = getattr(getattr(_authority(ctx), "store", None), "commit_time_utc_ms", None)
            if not isinstance(oid, str) or not callable(commit_time):
                return str(_record_value(snapshot, "park_reason") or ""), float("inf")
            wake_ms = commit_time(oid)
        except Exception:  # noqa: BLE001 -- without a park time a label removal cannot safely release the claim
            return str(_record_value(snapshot, "park_reason") or ""), float("inf")
        if type(wake_ms) is not int or wake_ms < 1:
            return str(_record_value(snapshot, "park_reason") or ""), float("inf")
        # Keep the commit timestamp as the boundary; compare label events at their available precision.
    return str(_record_value(snapshot, "park_reason") or ""), wake_ms / 1000


def _passed_over(ctx, number, what, exc):
    """Leave the reason in the log when work stays parked because something of it could not be read (#910)."""
    if callable(log := getattr(ctx.pc, "log", None)):
        log(f"#{number} passed over: its {what} could not be read: {str(exc)[:140]}")
    return False


def _valid_saved_state(ctx, number, state):
    """A saved workflow is an object with a string status when one is present."""
    if not isinstance(state, dict):
        return _passed_over(ctx, number, "saved work", TypeError("saved state is not an object"))
    status = state.get("status")
    if status is not None and not isinstance(status, str):
        return _passed_over(ctx, number, "saved work", TypeError("saved status is not a string"))
    return True


def _local_save(ctx, number):
    """This host's PR save: {} without one, None when unreadable or malformed."""
    try:
        path = ctx.pc.state_path(number)
        state = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _passed_over(ctx, number, "saved work", exc)
        return None
    if not _valid_saved_state(ctx, number, state):
        return None
    return state


def _park_released(ctx, number, snapshot):
    """Whether a person released a NEEDS-PERSON park (#640). Selection, the claim gate and the wake all decide here.

    Released only when a fresh GitHub read has a label list without chain/needs-person, GitHub's issue timeline has its
    latest chain/needs-person event 'unlabeled' and newer than the park (a removal before the park, or a park whose label
    never landed, is not a release), and a cap park has ledger room. The saved checkpoint is not read, so a stale one
    cannot block a release. Unreadable data is never a release.
    """
    label = getattr(ctx.pc, "NEEDS_PERSON_LABEL", "chain/needs-person")
    try:
        park = _person_park(ctx, number, snapshot)
        if park is None:
            return False
        reason, parked = park
        cap_reason = getattr(ctx.pc, "AGENT_CAP_WHY", "total agent-run cap reached")
        if reason.startswith(cap_reason) and not _cap_has_room(ctx, number):
            return False
        row = ctx.pc.pr_info(number, fresh=True)
        if not isinstance(row, dict) or not isinstance(row.get("labels"), list) or label in _label_names(row):
            return False
        events = ctx.pc.label_events(number)
    except Exception as exc:  # noqa: BLE001 -- the ledger, GitHub or the timeline unreadable: not a release
        return _passed_over(ctx, number, "release by a person", exc)
    return bool(events) and events[-1][0] == "unlabeled" and events[-1][1] > parked


def _checks_finished_here(ctx, pr):
    """Whether a free thread may go on with this exact head: every check finished before the review (#772), or it passed
    everything and only the last save of its landing was lost, which leaves READY with the landing's own fields (#918)."""
    state = _local_save(ctx, pr["number"])
    if not state or not pr.get("headRefOid"):
        return False
    if state.get("status") == "READY":
        # The landing writes both after every approval. Without them an approval can still be missing (#920).
        landing = bool(state.get("reviewer")) and state.get("gate_head") == state.get("head") == pr["headRefOid"]
        return landing and getattr(getattr(ctx, "a", None), "land", True)
    return (state.get("status"), state.get("ci_wait")) == ("WAITING-CI", "review") and state.get("ci_settled") == pr["headRefOid"]


def _has_approval_label(ctx, pr):
    """The cheap look at the list row; human_signal decides whether the label is an approval."""
    return (
        isinstance(pr, dict)
        and isinstance(pr.get("labels"), list)
        and getattr(ctx.pc, "HUMAN_LABEL", None) in _label_names(pr)
    )


def _approved_here(ctx, pr):
    """Whether this host's save waits for a person and that person has approved it: any free thread may go on with it (#835)."""
    if not _has_approval_label(ctx, pr):
        return False
    try:
        state = _local_save(ctx, pr["number"])
        if state is None:
            return False
        current_head = pr.get("headRefOid")
        if (
            state.get("status") != "AWAIT-HUMAN"
            or not current_head
            or state.get("gate_head") != current_head
            or ctx.pc.human_signal(pr["number"], state)[0] != "approved"
        ):
            return False
        ctx.shared.approved_prs.add(pr["number"])
        return True
    except Exception as exc:  # noqa: BLE001 -- an unreadable approval leaves it to the next look
        ctx.pc.log(f"#{pr['number']} keeps waiting, its approval could not be read: {str(exc)[:140]}")
        return False


def _parked_pr_with_finished_checks(ctx, rows, settled, issues, order):
    """A parked PR whose checks have finished although no resume pass looked yet: a pass can be busy with one PR for hours (#902)."""
    pc = ctx.pc
    parked = {}
    for row in rows:
        number = row.get("number")
        if number in settled or pc.exclusion(number, row.get("headRefName") or ""):
            continue
        state = _local_save(ctx, number)
        if state and (state.get("status"), state.get("ci_wait")) == ("WAITING-CI", "review"):
            parked[number] = (row, state)
    if not parked or pc.DRY or pc.resume_worker_limit() <= 1:  # with one thread, resume runs these reviews itself
        return None
    ranked = [row for row, _state in parked.values()]
    _rank_open_prs(ctx, ranked, issues, order)
    for row in ranked:
        pc.leave_settled_to_a_thread(row["number"], parked[row["number"]][1])
        if _checks_finished_here(ctx, row) and _pr_is_candidate(ctx, row):
            ctx.shared.refused_pr_number = None
            selected = _first_available(ctx, "pr", [row], preferred_numbers={row["number"]})
            if selected and ctx.shared.refused_pr_number != row["number"]:
                return row
    return None


def moved_since_the_gate(pr, state):
    """Whether a pull request got a new commit while it waited for a person: a free thread may review it (#787)."""
    saved, current = state.get("gate_head") or state.get("head"), pr.get("headRefOid")
    return isinstance(saved, str) and isinstance(current, str) and bool(saved) and bool(current) and saved != current


def _pr_is_candidate(ctx, pr):
    pc = ctx.pc
    n = pr.get("number")
    if type(n) is not int or not pc.is_our_author(
        (pr.get("author") or {}).get("login")
    ):
        return False
    if not _targets_configured_base(ctx, pr) and (
        pr.get("isCrossRepository") is not False or _stacked_reason(ctx, pr)
    ):
        return False
    branch = pr.get("headRefName") or ""
    if pc.exclusion(n, branch) or pc.batch_pr_reason(n, branch):
        return False
    state = _local_save(ctx, n)
    if state is None:
        return False
    status = state.get("status")
    stop_why = str(state.get("why") or "")
    saved_head = state.get("head")
    current_head = pr.get("headRefOid")
    moved_batch_ready = False
    if status == "BATCH-READY" and getattr(getattr(pc, "CFG", None), "land_mode", None) == "batch":
        approved_head = state.get("gate_head") or saved_head
        batch_member = getattr(pc, "batch_member_reason", None)
        try:
            in_open_group = callable(batch_member) and bool(batch_member(n))
        except Exception:  # noqa: BLE001 -- uncertain batch membership must stay with the batch
            in_open_group = True
        moved_batch_ready = (
            not in_open_group
            and isinstance(approved_head, str)
            and bool(approved_head)
            and isinstance(current_head, str)
            and bool(current_head)
            and current_head != approved_head
        )
    new_head_lift = (
        status in ("STUCK", "POLICY-HOLD")
        and isinstance(saved_head, str)
        and bool(saved_head)
        and isinstance(current_head, str)
        and bool(current_head)
        and saved_head != current_head
    )
    # GitHub can reopen a PR at the same head. A local CLOSED record on the host
    # that saw its closure should agree with a fresh host when GitHub reports OPEN.
    if state.get("status") == "CLOSED" and pr.get("state") != "OPEN":
        return False
    if (
        (
            state.get("operator_stopped")
            and state.get("status") != "STOPPED"
        )
        or (
            status == "STOPPED"
            and (
                stop_why.startswith("STOP file")
                or (state.get("operator_stopped") and not stop_why.startswith("doctor:"))
            )
        )
        or (status in ("STUCK", "POLICY-HOLD") and not new_head_lift)
        or status == "MERGED"
    ):
        return False
    shared = getattr(ctx, "shared", None)
    if shared is not None and getattr(shared, "enabled", False):
        local_person_park = (
            state.get("status") == "NEEDS-PERSON" and not _is_configuration_park(ctx, state)
        )
        if local_person_park:
            labels = pr.get("labels")
            if not isinstance(labels, list) or getattr(ctx.pc, "NEEDS_PERSON_LABEL", "chain/needs-person") in _label_names(pr):
                return False
        try:
            _claim_status, snapshot, _resource = _read_candidate_claim(ctx, "pr", n)
        except Exception as exc:  # noqa: BLE001 -- this early gate must preserve claim-store failures
            raise RuntimeError(f"cannot read shared pr ownership: {str(exc)[:140]}") from exc
        person_park = (
            _person_park(ctx, n, snapshot)
            if snapshot is not None or local_person_park
            else None
        )
        if person_park is not None:
            reason, _parked_at = person_park
            park_state = state if state.get("status") == "NEEDS-PERSON" else {
                "status": "NEEDS-PERSON", "why": reason,
            }
            if not _is_configuration_park(ctx, park_state, reason) and not _park_released(ctx, n, snapshot):
                return False
        elif local_person_park:
            return False
    elif state.get("status") == "NEEDS-PERSON" and not _is_configuration_park(ctx, state):
        # The list row only filters. The claim and GitHub's timeline decide a release, the same way the claim gate does.
        labels = pr.get("labels")
        if not isinstance(labels, list) or getattr(ctx.pc, "NEEDS_PERSON_LABEL", "chain/needs-person") in _label_names(pr):
            return False
        claim_status, snapshot, _resource = _read_candidate_claim(ctx, "pr", n)
        if claim_status != "ready" or not _park_released(ctx, n, snapshot):
            return False
    if (
        state.get("status") == "RESTING"
        and state.get("head") == pr.get("headRefOid")
        and time.time() < (state.get("rest_until") or 0)
    ):
        return False
    if state.get("status") in (
        "AWAIT-HUMAN",
        "WAITING-CI",
        "READY",
        "BATCH-READY",
        "LAND-STOPPED",
    ):
        if moved_batch_ready:
            return True
        if status == "AWAIT-HUMAN" and ctx.external_entry in ("auto", "pick"):
            moved = moved_since_the_gate(pr, state)
            if moved:
                if hasattr(ctx.shared, "moved_prs"):
                    ctx.shared.moved_prs.add(n)
                return True
            return _approved_here(ctx, pr)
        # These are resume-owned states; only the resume entry is allowed to reclaim them. One it left to a thread is free.
        return (
            ctx.external_entry == "resume"
            or ctx.external_context.get("resume_saved_state") == n
            or _checks_finished_here(ctx, pr)
            or _approved_here(ctx, pr)
        )
    return True


def remote_resume_candidates(ctx):
    """Find parked PRs whose latest workflow state exists only in remote checkpoints."""
    from shared_checkpoint import (
        CheckpointConfigurationMismatch,
        cleanup_stale_checkpoints,
    )

    statuses = set(getattr(ctx.pc, "RESUME_OWNED", ()))
    if not statuses:
        statuses = {
            "AWAIT-HUMAN",
            "WAITING-CI",
            "LAND-STOPPED",
            "READY",
            "BATCH-READY",
            "RECOVERY-RETRY",
        }
    if getattr(getattr(ctx.pc, "CFG", None), "land_mode", None) == "batch":
        statuses.discard("BATCH-READY")
    authority = _authority(ctx)
    if not getattr(ctx.pc, "DRY", False) and callable(
        getattr(getattr(authority, "store", None), "list_checkpoint_refs", None)
    ):
        def resource_state(resource):
            client = ctx.pc.gh_client()
            if resource.kind.value == "pr":
                return client.pr(resource.number, max_age=0).get("state")
            if resource.kind.value == "issue":
                return client.issue(resource.number, max_age=0).get("state")
            return None

        try:
            cleanup_stale_checkpoints(
                authority,
                resource_state,
                repository=ctx.pc.REPO,
                log=ctx.pc.log,
            )
        except Exception as exc:  # noqa: BLE001 -- cleanup must not block checkpoint recovery
            ctx.pc.log(
                "shared checkpoint cleanup: removed=0 stayed=unknown "
                f"(pass failed: {str(exc)[:120]})"
            )
    results = []
    for pr in _open_prs(ctx):
        number = pr.get("number")
        if type(number) is not int:
            continue
        if not ctx.pc.is_our_author((pr.get("author") or {}).get("login")):
            continue
        if (pr.get("baseRefName") or ctx.pc.CFG.branch) != ctx.pc.CFG.branch:
            continue
        resource = _resource(ctx, "pr", number)
        snapshot = authority.read(resource)
        if snapshot is None or _claim_lifecycle(snapshot) != "waiting":
            continue
        if why := ctx.pc.exclusion(number, pr.get("headRefName") or ""):
            branch = pr.get("headRefName") or ""
            try:
                numbered, prefixes = ctx.pc.excluded(), ctx.pc.excluded_branches()
            except (AttributeError, OSError, UnicodeError):
                numbered, prefixes = {}, {}
            if (number in numbered or any(branch.startswith(prefix) for prefix in prefixes)):
                import shared_capacity

                try:
                    released = shared_capacity.release_held_ci_wait(authority, snapshot)
                except Exception as exc:  # noqa: BLE001 -- a failed cleanup must not block other resume candidates
                    ctx.pc.log(f"#{number} held CI place cleanup failed: {str(exc)[:140]}")
                else:
                    if released:
                        place_log.note(ctx.pc, "pr", number, place_log.GAVE_BACK,
                                       "it is on the hold list and only waits for CI checks", echo=False)
            place_log.note(ctx.pc, "pr", number, place_log.NOT_TRIED, why, echo=False)
            continue
        try:
            remote = _read_remote_checkpoint(ctx, resource)
        except CheckpointConfigurationMismatch as exc:
            message = f"cannot resume parked PR #{number}: {exc}"
            ctx.pc.log(message)
            if not _read_only_observer(ctx):
                writer = getattr(ctx.pc, "set_state", None)
                if callable(writer):
                    writer(number, why=message)
            continue
        except Exception as exc:
            raise SharedStepError(
                f"remote checkpoint for parked PR #{number} is unavailable: {str(exc)[:140]}"
            ) from exc
        if remote is None:
            continue
        current = remote.claim_snapshot
        if (
            current.record.generation != snapshot.record.generation
            or _claim_lifecycle(current) != "waiting"
        ):
            continue
        _clear_checkpoint_mismatch_reason(ctx, resource)
        workflow_state = remote.manifest.get("workflow_state")
        if workflow_state is None:
            workflow_state = {}
        if not isinstance(workflow_state, dict):
            _passed_over(ctx, number, "saved work", TypeError("checkpoint workflow state is not an object"))
            continue
        state = workflow_state.get("saved_state")
        if state is not None and not _valid_saved_state(ctx, number, state):
            continue
        if isinstance(state, dict) and (
            state.get("status") in statuses
            or (_limit_park(ctx, current) and state.get("status") not in _HELD)
        ):
            results.append((number, state))
    return sorted(results, key=lambda item: item[0])


def _resume_candidates(ctx):
    requested = ctx.external_context.get("resume_candidates")
    if requested is not None:
        return list(requested)
    excluded = set(ctx.external_context.get("resume_exclude_numbers") or ())
    candidates: dict[int, dict] = {}
    for state_path in ctx.pc.pr_state_files():
        try:
            number = int(state_path.parent.name)
        except ValueError:
            continue
        if number in excluded:
            continue
        try:
            state = json.loads(state_path.read_text())
        except (OSError, ValueError, TypeError) as exc:
            _passed_over(ctx, number, "saved work", exc)
            continue
        if not _valid_saved_state(ctx, number, state):
            continue
        if state.get("status") in ctx.pc.RESUME_OWNED:
            candidates[number] = state
    for number, state in remote_resume_candidates(ctx):
        if number not in excluded:
            candidates[number] = state
    return sorted(candidates.items(), key=lambda item: item[0])


def _label_names(row):
    return {label["name"] if isinstance(label, dict) else label for label in row.get("labels") or []}


def _priority(row, order):
    names = _label_names(row)
    return next((index for index, name in enumerate(order) if name in names), len(order))


def _linked_issue_numbers(ctx, pr, *, require_repository=False):
    """Project same-repository closing refs for shared scheduling and reporting."""
    found = set()
    for reference in pr.get("closingIssuesReferences") or []:
        if not isinstance(reference, dict):
            continue
        number = reference.get("number")
        if type(number) is not int or number < 1:
            continue
        repository = reference.get("repository")
        if isinstance(repository, dict):
            repository = repository.get("nameWithOwner")
        if require_repository and not repository:
            continue
        if "repository" in reference and not repository:
            continue
        if repository and str(repository).casefold() != ctx.pc.REPO.casefold():
            continue
        found.add(number)
    # GitHub's unqualified Fixes/#N and issue-N references are scoped to this
    # repository. The closingIssuesReferences path above requires an owner in
    # shared mode because it can point at an issue in another repository.
    for value in re.findall(
        r"(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+#(\d{1,18})(?!\d)",
        pr.get("body") or "",
        re.IGNORECASE,
    ):
        try:
            found.add(int(value))
        except ValueError:
            continue
    for value in re.findall(r"\(#(\d{1,18})(?!\d)\)", pr.get("title") or ""):
        try:
            found.add(int(value))
        except ValueError:
            continue
    for value in re.findall(r"issue-(\d{1,18})(?!\d)", pr.get("headRefName") or ""):
        try:
            found.add(int(value))
        except ValueError:
            continue
    return found


def _eligible_issues(ctx, prs, issue_rows=None):
    pc = ctx.pc
    policy = _settings(ctx, "shared_pick_issue")
    blocked = set(policy.get("blocked_labels", pc.BLOCK_LABELS))
    eligible = set(policy.get("eligible_labels", ["bug", "status/ready-for-agent", "status/accepted"]))
    managed_label = policy.get("dependency_managed_label", "status/dependency-managed")
    dependency_blocked_label = policy.get("dependency_blocked_label", "status/blocked-by-dependency")
    order = policy.get("priority_order", [f"priority/p{i}" for i in range(4)])
    ties = policy.get("tie_breakers", ["ready_for_agent", "bug", "oldest_issue_number"])
    dependency_blocked_is_general_hold = any(
        label.casefold() == dependency_blocked_label.casefold() for label in blocked
    )
    linked = {number for pr in prs for number in _linked_issue_numbers(ctx, pr, require_repository=True)}
    excluded = pc.excluded_issues() if policy.get("respect_excluded_issues", True) else {}
    history = pc.build_history()
    rows = _open_issues(ctx) if issue_rows is None else issue_rows
    status_reader = getattr(pc, "issue_branch_statuses", None)
    branch_statuses = status_reader(rows) if callable(status_reader) else {}
    ctx.shared.issue_branch_statuses = branch_statuses
    preliminary = []
    for issue in rows:
        n, names = issue.get("number"), _label_names(issue)
        managed = managed_label in names
        held = names & blocked - {_REPRO_REQUIRED_LABEL}  # this one is looked at last, below
        if managed and not dependency_blocked_is_general_hold:
            held.discard(dependency_blocked_label)
        qualifies = bool(names & eligible) or managed and dependency_blocked_label in names
        if type(n) is not int or n in linked or n in excluded or held or not qualifies:
            continue
        branch_status = branch_statuses.get(n) or {}
        if branch_status.get("held") or branch_status.get("merged"):
            continue
        if policy.get("exclude_assigned", True) and issue.get("assignees"):
            continue
        if pc.local_issue_work(n, history, skip_failed=policy.get("skip_previously_blocked_or_failed", True),
                               respect_cooldown=policy.get("respect_build_error_cooldown", True),
                               issue_updated_at=issue.get("updatedAt")):  # else one `gh issue view` per old failure (#733)
            continue
        preliminary.append(issue)

    if not preliminary:
        return []
    try:
        dependency_counts = _native_dependency_counts(ctx)
    except Exception as exc:  # noqa: BLE001 -- an unreadable dependency state cannot pass the hard gate
        for issue in preliminary:
            _dependency_read_failure(ctx, issue["number"], exc)
        return []

    candidates = []
    for issue in preliminary:
        n = issue["number"]
        try:
            open_blockers = _open_native_blocker_count(dependency_counts, n)
        except SharedStepError as exc:
            _dependency_read_failure(ctx, n, exc)
            continue
        if open_blockers:
            pc.log(f"issue #{n} skipped: {open_blockers} open native blocker(s)")
            continue
        names = _label_names(issue)
        ranks = {"ready_for_agent": "status/ready-for-agent" not in names, "bug": "bug" not in names,
                 "oldest_issue_number": n}
        candidates.append(((_priority(issue, order), *(ranks[key] for key in ties), n), issue))
    return [item for _, item in sorted(candidates, key=lambda pair: pair[0])]


def _handoff_retry_candidates(ctx, prs, issue_rows):
    """Find eligible parked handoffs whose exact existing open PR can be reconciled."""
    if ctx.pc.NO_BUILD.exists():
        return []
    linked = {number for pr in prs for number in _linked_issue_numbers(ctx, pr, require_repository=True)}
    policy = _settings(ctx, "shared_pick_issue")
    order = policy.get("priority_order", [f"priority/p{i}" for i in range(4)])
    ties = policy.get("tie_breakers", ["ready_for_agent", "bug", "oldest_issue_number"])
    candidates = []
    for issue in issue_rows:
        number = issue.get("number")
        if type(number) is not int or number not in linked:
            continue
        route, snapshot, _resource_id = _read_candidate_claim(ctx, "issue", number)
        if route != "handoff_retry":
            continue
        details = _confirmed_handoff_retry(ctx, snapshot, automatic=True)
        if details is None:
            continue
        names = _label_names(issue)
        ranks = {
            "ready_for_agent": "status/ready-for-agent" not in names,
            "bug": "bug" not in names,
            "oldest_issue_number": number,
        }
        candidate = dict(issue, handoff_retry=True, handoff_pr=details["pr"])
        candidates.append(((_priority(issue, order), *(ranks[key] for key in ties), number), candidate))
    if not candidates:
        return []
    try:
        dependency_counts = _native_dependency_counts(ctx)
    except Exception as exc:  # noqa: BLE001 -- an unreadable dependency state cannot pass the handoff gate
        for _, issue in candidates:
            _dependency_read_failure(ctx, issue["number"], exc)
        return []

    available = []
    for key, issue in candidates:
        try:
            open_blockers = _open_native_blocker_count(dependency_counts, issue["number"])
        except SharedStepError as exc:
            _dependency_read_failure(ctx, issue["number"], exc)
            continue
        if open_blockers:
            ctx.pc.log(f"issue #{issue['number']} skipped: {open_blockers} open native blocker(s)")
            continue
        if not _has_repro(ctx, issue):
            continue
        available.append((key, issue))
    return [item for _, item in sorted(available, key=lambda pair: pair[0])]


_REPRO = re.compile(r"(?im)^[ \t]*(?:[-*][ \t]*)?(?:#{1,6}[ \t]*|\*\*)?(?:exact |minimal )?"
                    r"(?:steps to reproduce|how to reproduce|reproduce|reproduction|repro|(?:root )?cause)\b"
                    r"|^<!-- main-red:[0-9a-f]{40} -->")
_REPRO_REQUIRED_LABEL = "status/needs-repro"


def _change_repro_mark(ctx, issue, *, add):
    """Change the visible missing-reproduction label and keep this issue snapshot current."""
    if getattr(ctx.pc, "DRY", False):
        return False
    number = issue["number"]
    edit = ["issue", "edit", str(number), "-R", ctx.pc.REPO, "--add-label" if add else "--remove-label",
            _REPRO_REQUIRED_LABEL]
    try:
        gh = ctx.pc.github.run  # not pc.sh: it refuses a write without a claim, and the claim comes after the choice (#894)
        if gh(edit, check=not add).returncode:  # the repository may not have this label yet
            gh(["label", "create", _REPRO_REQUIRED_LABEL, "-R", ctx.pc.REPO, "--color", "fbca04",
                "--description", "The text has no steps to reproduce and names no cause"])
            gh(edit, check=True)
    except Exception as exc:  # noqa: BLE001 -- a failed mark must not let an incomplete bug start
        action = "add" if add else "remove"
        ctx.pc.log(f"issue #{number} not picked: could not {action} {_REPRO_REQUIRED_LABEL}: {str(exc)[:140]}")
        return False

    labels = list(issue.get("labels") or [])
    names = {label["name"] if isinstance(label, dict) else label for label in labels}
    if add and _REPRO_REQUIRED_LABEL not in names:
        label = {"name": _REPRO_REQUIRED_LABEL} if any(isinstance(value, dict) for value in labels) \
            else _REPRO_REQUIRED_LABEL
        labels.append(label)
    elif not add:
        labels = [label for label in labels
                  if (label.get("name") if isinstance(label, dict) else label) != _REPRO_REQUIRED_LABEL]
    issue["labels"] = labels
    return True


def _has_repro(ctx, issue):
    """Whether the automatic selector may build a bug, with a label explaining missing details."""
    names = _label_names(issue)
    is_marked = _REPRO_REQUIRED_LABEL in names
    if "bug" not in names:
        return not is_marked  # the loop marks only bugs: a person set this one, and it stays
    number = issue["number"]
    body = ctx.pc.gh_client().get(f"repos/{ctx.pc.REPO}/issues/{number}", max_age=0,
                                  project=lambda data: {"body": data.get("body")})["body"]
    if _REPRO.search(body or ""):
        return not is_marked or _change_repro_mark(ctx, issue, add=False)
    ctx.pc.log(f"issue #{number} not picked: its description has no reproduction steps and names no cause")
    if not is_marked:
        _change_repro_mark(ctx, issue, add=True)
    return False


def _first_available(ctx, kind, rows, preferred_numbers=None, prefer_woken=False):
    """Return the first available row, preferring ranked rows with one of these numbers, finished checks or an approval.

    A preferred row that was refused for lack of a place comes after those that still have theirs (#910).
    """
    fallback = refused = None
    for row in rows:
        elsewhere = False
        if kind == "pr" and _has_approval_label(ctx, row):
            try:
                elsewhere = not ctx.pc.state_path(row["number"]).exists()
            except Exception as exc:  # noqa: BLE001 -- an unreadable local save cannot prove only shared state knows
                _passed_over(ctx, row["number"], "saved work", exc)
        if refused and row["number"] not in (preferred_numbers or ()) and not elsewhere:
            continue  # only one that has finished can still go first; each look at a claim costs reads
        state, snapshot, _ = _read_candidate_claim(ctx, kind, row["number"])
        if state == "unresolved":
            raise SharedStepError(f"unknown ownership for {kind} #{row['number']}")
        if state not in ("ready", "stale"):
            continue
        woken = bool(
            kind == "pr"
            and snapshot
            and _claim_lifecycle(snapshot) == "waiting"
            and (_record_value(snapshot, "wake_condition") or "").removeprefix("status:") in ("WAITING-CI", "AWAIT-HUMAN")
        )
        if snapshot and _claim_lifecycle(snapshot) == "waiting":
            if kind == "pr":
                selected = {
                    "kind": "pr", "number": row["number"], "pr": row, "requested": False
                }
                finished_here = row["number"] in (preferred_numbers or ())
                if not finished_here and not _resting_claim_wake_satisfied(ctx, selected, snapshot):
                    continue
            elif not (
                str(_record_value(snapshot, "wake_condition") or "").startswith(
                    ("preflight-pr:", "build-error-until:")
                )
                or (
                    _record_value(snapshot, "wake_condition") == "status:BUILD-FAILED"
                    and ctx.pc.local_issue_reconsiderable(row["number"])
                )
                or _issue_rate_limit_wakes(ctx, snapshot)
            ):
                continue
        if snapshot and kind == "issue" and any(
            link.kind.value == "pr" and ctx.pc.pr_info(link.number)["state"] == "OPEN"
            for link in snapshot.record.linked_resources
        ):
            continue
        if kind == "issue" and not _has_repro(ctx, row):
            continue
        if elsewhere and snapshot and _approved_landing(ctx, snapshot, row["number"]):  # only the shared save knows of it
            ctx.shared.settled_pr_number = row["number"]
            return row
        if not preferred_numbers and not prefer_woken:
            return row
        if row["number"] in (preferred_numbers or ()) or (prefer_woken and woken):
            if (_record_value(snapshot, "stage") == "capacity-full"
                    and row["number"] not in getattr(ctx.shared, "approved_prs", ())):  # an approved one needs no free place
                refused = refused or row
                continue
            if woken and prefer_woken:
                ctx.shared.settled_pr_number = row["number"]
            return row
        if fallback is None:
            fallback = row
    if refused:
        ctx.shared.refused_pr_number = refused["number"]
    return refused or fallback


def _rank_open_prs(ctx, prs, issues, order):
    priorities = {issue["number"]: _priority(issue, order) for issue in issues}
    for pr in prs:
        pr["prio"] = min([_priority(pr, order)] + [
            priorities.get(n, len(order))
            for n in _linked_issue_numbers(ctx, pr, require_repository=True)
        ])
    # Equal priorities take turns: never served first, then the longest wait. By number, failed reviews kept coming back first (#1036).
    served = getattr(ctx.pc, "last_agent_runs", dict)()
    fallback_groups = {
        (row["prio"], row.get("mergeStateStatus") == "DIRTY")
        for row in prs
        if row["number"] in served and served[row["number"]][0] is None
    }

    def sort_key(row):
        group = (row["prio"], row.get("mergeStateStatus") == "DIRTY")
        number = row["number"]
        run = served.get(number)
        if run is None:
            return (*group, 0, 0, number)
        if group in fallback_groups:
            return (*group, 1, run[1], number)
        return (*group, 1, run[0], number)

    prs.sort(key=sort_key)


def preview_prs(pc):
    """Read the same eligibility and ownership records as the scheduler for the board and loop."""
    ctx = SimpleNamespace(pc=pc, node="shared_select", external_entry="pick", external_context={"preview": True})
    init(ctx)
    prs = _open_prs(ctx, files=True)
    issues = _open_issues(ctx) if prs else []
    order = _settings(ctx, "shared_pick_issue").get("priority_order", [f"priority/p{i}" for i in range(4)])
    _rank_open_prs(ctx, prs, issues, order)
    for row in prs:
        reason = None
        if not _pr_is_candidate(ctx, row):
            stacked = _stacked_reason(ctx, row) if row.get("isCrossRepository") is False else None
            reason = stacked or "excluded by PR eligibility or saved workflow state"
            number = row.get("number")
            label = getattr(pc, "NEEDS_PERSON_LABEL", "chain/needs-person")
            if (
                isinstance(row.get("labels"), list)
                and label in _label_names(row)
            ):
                state = (_local_save(ctx, number) or {}) if type(number) is int else {}
                if state.get("status") == "NEEDS-PERSON":
                    reason = f"{label} label is still applied"
        else:
            state, snap, _ = _read_candidate_claim(ctx, "pr", row["number"])
            if snap and state not in ("ready", "stale"):
                reason = f"shared {_claim_lifecycle(snap)} on {snap.record.environment_id}"
            elif snap and _claim_lifecycle(snap) == "waiting":
                selected = {
                    "kind": "pr", "number": row["number"], "pr": row, "requested": False
                }
                if not _resting_claim_wake_satisfied(ctx, selected, snap):
                    reason = f"shared {_claim_lifecycle(snap)} on {snap.record.environment_id}"
        row.update(owner=reason, size=row["additions"] + row["deletions"],
                   ui=any(pc.UI_RE.search(file["path"]) for file in row["files"]))
    return prs


def _open_pr_places_full(ctx, prs):
    """Whether max_open_prs leaves no place for a new issue; says so in the log."""
    import shared_capacity

    limits = getattr(ctx, "limits", None) or {}
    limit = limits.get("max_open_prs", getattr(ctx.pc, "LIM", {}).get("max_open_prs", float("inf")))
    ours = {row["number"] for row in prs
            if type(row.get("number")) is int and ctx.pc.is_our_author((row.get("author") or {}).get("login"))}
    taken = shared_capacity.open_pr_places_taken(
        _authority(ctx), ctx.pc.REPO, max_open_prs=limit, open_prs=ours)
    if taken is not None:
        ctx.pc.log(f"no new issue is chosen: {taken} of {limit:g} open chain PR places are taken (max_open_prs)")
    return taken is not None


def _choose(ctx):
    entry = ctx.external_entry or "auto"
    requested = ctx.external_context
    ctx.shared.candidate_prs = []
    ctx.shared.settled_pr_number = None
    if entry in ("run", "land"):
        number = requested.get("requested_pr", ctx.pr)
        return (
            {"kind": "pr", "number": number, "requested": True}
            if type(number) is int
            else None
        )
    if entry == "issue":
        number = requested.get("requested_issue", ctx.pr)
        return (
            {"kind": "issue", "number": number, "requested": True}
            if type(number) is int
            else None
        )
    if entry == "scout":
        return None
    if entry == "resume":
        candidates = _resume_candidates(ctx)
        if candidates:
            number, state = candidates[0]
            ctx.shared.resume_status = state
            return {"kind": "pr", "number": int(number), "requested": False}
        return None

    all_prs = _open_prs(ctx)
    ctx.shared.approved_prs = set()
    ctx.shared.moved_prs = set()
    ctx.shared.refused_pr_number = None
    prs = [row for row in all_prs if _pr_is_candidate(ctx, row)]
    policy = _settings(ctx, "shared_select")
    order = _settings(ctx, "shared_pick_issue").get("priority_order", [f"priority/p{i}" for i in range(4)])
    issues = _open_issues(ctx) if prs or not ctx.pc.NO_BUILD.exists() else []
    _rank_open_prs(ctx, prs, issues, order)
    ctx.shared.candidate_prs = prs
    settled_prs = ctx.shared.approved_prs | ctx.shared.moved_prs | {
        pr["number"] for pr in prs if _checks_finished_here(ctx, pr)
    }
    selected_pr = _first_available(
        ctx, "pr", prs, preferred_numbers=settled_prs, prefer_woken=bool(issues)
    )
    ctx.shared.candidate_pr = selected_pr
    finished = selected_pr and (
        selected_pr["number"] in settled_prs
        or selected_pr["number"] == ctx.shared.settled_pr_number
    )
    refused = finished and selected_pr["number"] == ctx.shared.refused_pr_number
    if finished and not refused:
        return {"kind": "pr", "number": selected_pr["number"], "pr": selected_pr}
    if entry == "auto" and (parked := _parked_pr_with_finished_checks(ctx, all_prs, settled_prs, issues, order)):
        ctx.shared.candidate_pr = parked
        return {"kind": "pr", "number": parked["number"], "pr": parked}
    if refused:  # nothing else that is finished still has its place (#910)
        return {"kind": "pr", "number": selected_pr["number"], "pr": selected_pr}
    selected_issue = None
    if not ctx.pc.NO_BUILD.exists():
        candidates = _eligible_issues(ctx, all_prs, issues)
        handoff_retries = _handoff_retry_candidates(ctx, all_prs, issues)
        handoff_candidate = next(
            (
                issue
                for issue in handoff_retries
                if selected_pr is None
                or issue["handoff_pr"].get("number") == selected_pr["number"]
            ),
            None,
        )
        if handoff_candidate is not None:
            return {
                "kind": "issue",
                "number": handoff_candidate["number"],
                "issue": handoff_candidate,
                "handoff_retry": True,
                "handoff_pr": handoff_candidate["handoff_pr"],
            }
        if selected_pr:
            urgent = set(policy.get("urgent_issue_priorities", ["priority/p0", "priority/p1"]))
            candidates = [issue for issue in candidates if policy.get("urgent_issue_preempts_lower_priority_pr", True)
                          and _label_names(issue) & urgent and _priority(issue, order) < selected_pr["prio"]]
        if candidates and _open_pr_places_full(ctx, all_prs):
            candidates = []
        selected_issue = _first_available(ctx, "issue", candidates)
    if selected_issue:
        return {
            "kind": "issue",
            "number": selected_issue["number"],
            "issue": selected_issue,
        }
    if selected_pr:
        return {"kind": "pr", "number": selected_pr["number"], "pr": selected_pr}
    return None


def _issue_branch(issue):
    title = str(issue.get("title") or "fix")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "fix"
    return f"fix/issue-{issue['number']}-{slug}"


def _issue_branch_for_build(ctx, issue):
    number = issue["number"]
    branch_statuses = getattr(ctx.shared, "issue_branch_statuses", None)
    if not isinstance(branch_statuses, dict) or number not in branch_statuses:
        branch_statuses = dict(branch_statuses) if isinstance(branch_statuses, dict) else {}
        status_reader = getattr(ctx.pc, "issue_branch_statuses", None)
        if callable(status_reader):
            branch_statuses.update(status_reader([issue]))
        ctx.shared.issue_branch_statuses = branch_statuses
    status = branch_statuses.get(number)
    if status and (status.get("held") or status.get("merged")):
        return None, status

    snapshot = getattr(ctx.shared, "issue_snapshot", None)
    bound_ref = _record_value(snapshot, "owned_branch_ref") if snapshot is not None else None
    if isinstance(bound_ref, str) and bound_ref.startswith("refs/heads/"):
        return bound_ref.removeprefix("refs/heads/"), status

    branch = _issue_branch(issue)
    if status and status.get("branches"):
        branch = f"{branch}-retry-{uuid.uuid4().hex[:8]}"
    return branch, status


def _provider_timestamp(value):
    """Parse a provider timestamp or epoch value without guessing local time."""
    if type(value) in (int, float):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    result = parsed.timestamp()
    return result if math.isfinite(result) else None


def _reserved_branch(name):
    return str(name).startswith((
        "pr-chain-state/",
        "pr-chain-staging/",
        "pr-chain-checkpoints/",
        "pr-chain-evidence/",
        "pr-chain-discovery/",
        "pr-chain-environments/",
    ))


_HELD = ("POLICY-HOLD", "NEEDS-PERSON", "AWAIT-HUMAN", "STUCK")  # only a matching status-specific wake rule lifts these


def _limit_park(ctx, snapshot):
    """Whether a GitHub rate limit stopped this claim's run. The claim names the park; its checkpoint can predate it."""
    limit = getattr(ctx.pc, "LIMIT_WHY", None)
    return bool(limit and _record_value(snapshot, "wake_condition") == "status:RECOVERY-RETRY"
                and limit.search(_record_value(snapshot, "park_reason") or ""))


def _issue_rate_limit_wakes(ctx, snapshot):
    """Recheck an issue's exact parked claim and GitHub before retrying a limit."""
    if (snapshot is None or snapshot.record.resource.kind.value != "issue"
            or _claim_lifecycle(snapshot) != "waiting" or not _limit_park(ctx, snapshot)
            or _record_value(snapshot, "pending_effect") is not None
            or _record_value(snapshot, "handoff_status") is not None):
        return False
    try:
        current, _ = _confirmed_waiting_revision(
            ctx, snapshot, "status:RECOVERY-RETRY", require_checkpoint=False
        )
        if current is None:
            return False
        issue = ctx.pc.gh_json(
            "issue", "view", str(snapshot.record.resource.number), "-R", ctx.pc.REPO,
            "--json", "number,state",
        )
        return issue.get("number") == snapshot.record.resource.number and issue.get("state") == "OPEN"
    except Exception as exc:  # noqa: BLE001 -- unavailable authority or GitHub keeps the claim parked
        return _passed_over(ctx, snapshot.record.resource.number, "claim or state on GitHub", exc)


def _machine_park_wakes(ctx, selected, snapshot, state):
    """Whether a PR that the machinery parked, not its own code, can be taken up again; None leaves it to the saved status.

    A start by number or a moved head wakes a retryable state. A GitHub rate limit also ends by itself: a fresh PR read
    that succeeds shows that it is over (#546). Configuration-related NEEDS-PERSON parks wake once when the saved
    configuration or chain version changes. Other retryable states retry automatically at the same head up to RETRY_CAP,
    then wait for a person to remove chain/needs-person or push a new head (#547).
    """
    parked = (_record_value(snapshot, "wake_condition") or "").removeprefix("status:")
    limited = _limit_park(ctx, snapshot)
    if parked == "NEEDS-PERSON":
        if state.get("status") == parked and _is_configuration_park(
            ctx, state, _record_value(snapshot, "park_reason") or state.get("why")
        ):
            return True
        return _park_released(ctx, selected["number"], snapshot)
    if parked == "MODEL-LIMIT":  # the account, not the PR: free when the pause ends, on a new head or a start by number (#810)
        paused_until = getattr(ctx.pc, "model_limit_until", None)
        if selected.get("requested") is True or not callable(paused_until):
            return True
        limit_model = state.get("limit_model")
        if not isinstance(limit_model, str) or not limit_model:
            reason = str(_record_value(snapshot, "park_reason") or "")
            match = re.search(r"model command (.+?) is out of usage", reason)
            limit_model = match.group(1) if match else ""
        if not paused_until(limit_model):
            return True
        try:
            current_head = ctx.pc.branch_head(ctx.pc.pr_info(selected["number"], fresh=True))
        except Exception:  # noqa: BLE001 -- GitHub does not answer yet
            return False
        return bool(state.get("head") and current_head) and current_head != state.get("head")
    if not limited and parked not in getattr(ctx.pc, "RETRYABLE", ()):
        return None
    if state.get("status") in _HELD:
        return None
    if selected.get("requested") is True:
        return True
    try:
        info = ctx.pc.pr_info(selected["number"], fresh=True)
        current_head = ctx.pc.branch_head(info)
    except Exception as exc:  # noqa: BLE001 -- GitHub does not answer yet
        return _passed_over(ctx, selected["number"], "commit", exc)
    if limited:
        return True
    saved_head = state.get("head")
    if bool(saved_head and current_head) and current_head != saved_head:
        return True
    if parked == "STACK-DOWN" and not getattr(ctx.pc, "UI_STACK", None):
        return False
    limit = getattr(ctx.pc, "RETRY_CAP", None)
    if type(limit) is not int or limit <= 0 or not isinstance(current_head, str) or not current_head:
        return False
    retries = state.get("retries")
    tried = retries.get(current_head, 0) if isinstance(retries, dict) else 0
    if type(tried) is not int or tried < 0:
        tried = 0
    if tried < limit:
        return True
    needs_label = getattr(ctx.pc, "NEEDS_PERSON_LABEL", None)
    if (
        needs_label
        and state.get("chain_label") == needs_label
        and isinstance(info, dict)
        and "labels" in info
        and needs_label not in _label_names(info)
    ):
        return True
    return False


def claim_status_mismatch(snapshot, saved_state, number, end_states=None):
    """A parked status claim is safe to wake only while its saved PR status still matches."""
    if _claim_lifecycle(snapshot) != "waiting":
        return None
    condition = _record_value(snapshot, "wake_condition") or ""
    if not condition.startswith("status:"):
        return None
    expected = condition.removeprefix("status:")
    status_present = isinstance(saved_state, dict) and "status" in saved_state
    status = saved_state.get("status") if status_present else None
    if end_states is None:
        shared = getattr(config, "SHARED_CONFIG", None)
        workflow = shared.get("workflow", {}) if isinstance(shared, dict) else {}
        end_states = workflow.get("end_states", {}) if isinstance(workflow, dict) else {}
        if not end_states:
            try:
                import chain_engine

                end_states = chain_engine.release_end_states()
            except (ImportError, OSError, ValueError, KeyError):
                end_states = {}
    elif isinstance(end_states, dict) and "end_states" in end_states:
        end_states = end_states.get("end_states")
    if (
        not isinstance(end_states, dict)
        or expected not in end_states
        or not status_present
        or (status and status not in end_states)
    ):
        return None
    if status == expected:
        return None
    return f"PR #{number} claim waits for {condition} but saved status is {status or 'free'}"


def _wake_satisfied(ctx, selected, snapshot):
    if snapshot is None:
        return False, False
    lifecycle = _claim_lifecycle(snapshot)
    if lifecycle == "released":
        return True, True
    if lifecycle != "waiting":
        return False, False
    condition = _record_value(snapshot, "wake_condition")
    if (_limit_park(ctx, snapshot) and snapshot.record.resource.kind.value == "issue"
            and not _is_handoff_retry_park(snapshot)):
        return True, _issue_rate_limit_wakes(ctx, snapshot)
    if not condition:
        return False, False
    cooldown = re.fullmatch(r"build-error-until:([1-9][0-9]*)", condition)
    if cooldown and snapshot.record.resource.kind.value == "issue":
        try:
            current, _ = _confirmed_waiting_revision(ctx, snapshot, condition, require_checkpoint=False)
            return True, current is not None and time.time() >= int(cooldown.group(1))
        except Exception as exc:  # noqa: BLE001 -- unavailable authority cannot confirm the retry
            return True, _passed_over(ctx, snapshot.record.resource.number, "claim", exc)
    match = re.fullmatch(r"preflight-pr:([1-9][0-9]*)", condition)
    if match and snapshot.record.resource.kind.value == "issue":
        try:
            current, _ = _confirmed_waiting_revision(ctx, snapshot, condition, require_checkpoint=False)
            pr = ctx.pc.pr_info(int(match.group(1)), fresh=True)
            return True, current is not None and pr.get("state") in ("CLOSED", "MERGED")
        except Exception as exc:  # noqa: BLE001 -- unavailable provider data cannot wake the issue
            return True, _passed_over(ctx, snapshot.record.resource.number, "pull request", exc)
    # An explicit request or changed local evidence can wake a failed issue build.
    # The authoritative wake condition records the previous failure. Its checkpoint can
    # be an earlier pre-failure snapshot, so do not infer the wake from saved
    # workflow state inside that checkpoint.
    if (
        condition == "status:BUILD-FAILED"
        and snapshot.record.resource.kind.value == "issue"
        and (_is_explicit_issue_request(ctx, selected) or (
            isinstance(selected, dict) and type(selected.get("number")) is int
            and ctx.pc.local_issue_reconsiderable(selected["number"])
        ))
    ):
        try:
            current, _remote = _confirmed_waiting_revision(
                ctx, snapshot, condition, require_checkpoint=False
            )
            # No checkpoint is valid here only because the confirmed claim
            # revision above has no checkpoint pointer.
            return True, current is not None
        except Exception as exc:  # noqa: BLE001 -- provider or authority failure cannot confirm the retry
            return True, _passed_over(ctx, snapshot.record.resource.number, "claim", exc)
    if (
        condition == "status:RECOVERY-RETRY"
        and _is_handoff_retry_park(snapshot)
        and (
            _is_explicit_issue_request(ctx, selected)
            or (isinstance(selected, dict) and selected.get("handoff_retry") is True)
        )
    ):
        return True, _confirmed_handoff_retry(
            ctx, snapshot, automatic=not _is_explicit_issue_request(ctx, selected)
        ) is not None
    if condition == "status:BATCH-READY" and ctx.pc.CFG.land_mode == "batch":
        # Only a pass that listed this PR as approved (the batch step) takes it. A long pass still holds the older state of a
        # PR approved in the meantime, and taking that one back would stop its batch (#719).
        listed = dict(ctx.external_context.get("resume_candidates") or ()).get(selected["number"])
        if listed is not None and listed.get("status") != "BATCH-READY":
            return True, False
    checker = getattr(ctx.pc, "shared_wake_condition_satisfied", None)
    state = None
    remote = None
    remote_state = False
    try:
        from shared_checkpoint import CheckpointConfigurationMismatch
    except ImportError:
        CheckpointConfigurationMismatch = ()
    try:
        remote = _read_remote_checkpoint(ctx, snapshot.record.resource)
        if remote is not None:
            current = remote.claim_snapshot
            if (
                current.record.generation != snapshot.record.generation
                or not isinstance(snapshot.oid, str)
                or not snapshot.oid
                or current.oid != snapshot.oid
                or _claim_lifecycle(current) != "waiting"
            ):
                return True, False
            _clear_checkpoint_mismatch_reason(ctx, snapshot.record.resource)
            workflow_state = remote.manifest.get("workflow_state")
            if workflow_state is None:
                workflow_state = {}
            if not isinstance(workflow_state, dict):
                return True, _passed_over(
                    ctx, snapshot.record.resource.number, "saved work",
                    TypeError("checkpoint workflow state is not an object"),
                )
            saved = workflow_state.get("saved_state")
            if saved is not None:
                if not _valid_saved_state(ctx, snapshot.record.resource.number, saved):
                    return True, False
                state = saved
                remote_state = True
    except Exception as exc:  # noqa: BLE001 -- unknown remote checkpoint cannot fall back to stale local state
        if isinstance(exc, CheckpointConfigurationMismatch):
            resource = snapshot.record.resource
            ctx.why = (
                f"cannot resume {resource.kind.value} #{resource.number}: {exc}"
            )
            log = getattr(ctx.pc, "log", None)
            if callable(log):
                log(ctx.why)
            if not _read_only_observer(ctx):
                writer = getattr(
                    ctx.pc,
                    "issue_set" if resource.kind.value == "issue" else "set_state",
                    None,
                )
                if callable(writer):
                    writer(resource.number, why=ctx.why)
        else:
            _passed_over(ctx, snapshot.record.resource.number, "saved work", exc)
        # An unknown remote checkpoint cannot be replaced by an older local copy.
        return True, False
    if (
        remote is None
        and snapshot.record.resource.kind.value == "pr"
        and isinstance(selected, dict)
        and isinstance(selected.get("pr"), dict)
        and selected["pr"].get("state") == "OPEN"
        and all(
            _record_value(snapshot, field)
            for field in ("checkpoint_ref", "checkpoint_oid", "checkpoint_operation_id")
        )
    ):
        read_checkpoint_oid = getattr(
            _authority(ctx).store, "read_checkpoint_ref_oid", None
        )
        if callable(read_checkpoint_oid):
            try:
                if read_checkpoint_oid(snapshot.record.checkpoint_ref) is None:
                    return True, True
            except Exception as exc:  # noqa: BLE001 -- an unreadable ref cannot wake a fresh run
                return True, _passed_over(
                    ctx, snapshot.record.resource.number, "checkpoint branch", exc
                )
    if state is None:
        state = _local_save(ctx, selected["number"])
        if state is None:
            return True, False
    if mismatch := claim_status_mismatch(
        snapshot, state, selected["number"], getattr(ctx.pc, "FLOW", None)
    ):
        ctx.why = mismatch
        return True, False
    if callable(checker):
        return True, bool(checker(condition, selected))
    status = state.get("status")
    if snapshot.record.resource.kind.value == "pr":
        wakes = _machine_park_wakes(ctx, selected, snapshot, state)
        if wakes is not None:
            return True, wakes
    if (
        status in ("POLICY-HOLD", "STUCK")
        and condition == f"status:{status}"
        and snapshot.record.resource.kind.value == "pr"
    ):
        saved_head = state.get("head")
        if not isinstance(saved_head, str) or not saved_head:
            return True, False
        candidate = selected.get("pr")
        current_head = (
            candidate.get("headRefOid")
            if isinstance(candidate, dict) and candidate.get("number") == selected.get("number")
            else None
        )
        if not isinstance(current_head, str) or not current_head:
            try:
                info = ctx.pc.pr_info(selected["number"], fresh=True)
                current_head = ctx.pc.branch_head(info)
            except Exception as exc:  # noqa: BLE001 -- provider failure cannot confirm a changed head
                return True, _passed_over(ctx, selected["number"], "commit", exc)
        return True, (
            isinstance(current_head, str)
            and bool(current_head)
            and current_head != saved_head
        )
    if (
        status == "RECOVERY-RETRY"
        and snapshot.record.resource.kind.value == "pr"
    ):
        if isinstance(selected, dict) and selected.get("requested") is True:
            return True, True
        saved_head = state.get("head")
        if not isinstance(saved_head, str) or not saved_head:
            return True, False
        try:
            info = ctx.pc.pr_info(selected["number"], fresh=True)
            current_head = ctx.pc.branch_head(info)
            return True, (
                isinstance(current_head, str)
                and bool(current_head)
                and current_head != saved_head
            )
        except Exception as exc:  # noqa: BLE001 -- provider failure cannot confirm a changed head
            return True, _passed_over(ctx, selected["number"], "commit", exc)
    if status == "READY":
        return True, ctx.external_entry in ("resume", "land") or bool(
            selected.get("requested")
        )
    if status == "AWAIT-HUMAN":
        saved_head = state.get("gate_head") or state.get("head")
        unread = None
        if isinstance(saved_head, str) and saved_head:
            try:
                info = ctx.pc.pr_info(selected["number"], fresh=True)
                current_head = ctx.pc.branch_head(info)
            except Exception as exc:  # noqa: BLE001 -- provider failure cannot confirm a changed gate head
                current_head, unread = None, exc
            if isinstance(current_head, str) and current_head and current_head != saved_head:
                return True, True
        try:
            if ctx.pc.human_signal(selected["number"], state)[0] in ("approved", "feedback"):
                return True, True
            return True, unread is not None and _passed_over(ctx, selected["number"], "commit", unread)
        except Exception as exc:  # noqa: BLE001 -- a human signal transport error cannot wake parked work
            return True, _passed_over(ctx, selected["number"], "approval", exc)
    if status == "WAITING-CI":
        if state.get("ci_wait") == "review":
            head = state.get("head") or state.get("gate_head")
        else:
            head = state.get("gate_head") or state.get("head")
        if not head:
            return True, False
        try:
            info = ctx.pc.pr_info(selected["number"], fresh=True)
            current_head = ctx.pc.branch_head(info)
            if not isinstance(current_head, str) or not current_head:
                return True, False
            if current_head != head:
                # The dispatcher will review the new head and wait for its CI.
                return True, True
            return True, not ctx.pc.ci_pending(selected["number"], head)
        except Exception as exc:  # noqa: BLE001 -- a CI transport error cannot confirm the wake
            return True, _passed_over(ctx, selected["number"], "checks", exc)
    if status == "LAND-STOPPED":
        try:
            info = ctx.pc.pr_info(selected["number"], fresh=True)
            current_head = ctx.pc.branch_head(info)
            saved_head = state.get("head")
            if (
                not isinstance(current_head, str)
                or not current_head
                or not isinstance(saved_head, str)
                or not saved_head
            ):
                return True, False
            if current_head != saved_head:
                # The dispatcher checks the saved gate head and sends this
                # through a fresh review/audit before allowing another land.
                return True, True

            tries = (state.get("land_tries") or {}).get(current_head, 0)
            limit = getattr(ctx.pc, "LAND_TRIES", None)
            if type(limit) is int and type(tries) is int and tries >= limit:
                return True, False

            parked_updated_at = None
            wake_updated_at_utc_ms = _record_value(
                snapshot, "wake_updated_at_utc_ms"
            )
            if type(wake_updated_at_utc_ms) is int and wake_updated_at_utc_ms > 0:
                parked_updated_at = wake_updated_at_utc_ms / 1000
            if parked_updated_at is None and not remote_state:
                # Local-only checkpoints retain the historical mtime policy.
                # A remote checkpoint with no provider timestamp is historical
                # evidence: fail closed for update-only wakes on a fresh host.
                state_path = ctx.pc.state_path(selected["number"])
                if state_path.exists():
                    parked_updated_at = state_path.stat().st_mtime

            current_updated_at = _provider_timestamp(info.get("updatedAt"))
            if current_updated_at is None:
                current_updated_at = _provider_timestamp(
                    ctx.pc.pr_updated(selected["number"])
                )
            if (
                parked_updated_at is not None
                and current_updated_at is not None
                and current_updated_at > parked_updated_at
            ):
                return True, True
            if parked_updated_at is None:
                return True, False

            checks_info = ctx.pc.pr_checks(selected["number"])
            if ctx.pc.branch_head(checks_info) != saved_head:
                return True, False
            rollup = checks_info.get("statusCheckRollup") or []
            results = ctx.pc.kit.check_results(rollup)
            if any(
                results.get(name) not in ctx.pc.kit.PASSING_RESULTS
                for name in ctx.pc.CHECKS
            ):
                return True, False
            for check in rollup:
                if not isinstance(check, dict):
                    continue
                if check.get("status") == "COMPLETED":
                    finished_at = _provider_timestamp(check.get("completedAt"))
                elif check.get("state") not in (None, "PENDING"):
                    finished_at = _provider_timestamp(check.get("createdAt"))
                else:
                    continue
                if finished_at is not None and finished_at > parked_updated_at:
                    return True, True
            return True, False
        except Exception as exc:  # noqa: BLE001 -- all provider metadata is needed to confirm this wake
            return True, _passed_over(ctx, selected["number"], "state on GitHub", exc)
    if status == "BATCH-READY":
        if ctx.pc.CFG.land_mode != "batch" or ctx.external_entry == "resume":
            return True, True
        number = selected.get("number") if isinstance(selected, dict) else None
        approved_head = state.get("gate_head") or state.get("head")
        if type(number) is not int or not isinstance(approved_head, str) or not approved_head:
            return True, False
        batch_member = getattr(ctx.pc, "batch_member_reason", None)
        if callable(batch_member):
            try:
                if batch_member(number):
                    return True, False
            except Exception as exc:  # noqa: BLE001 -- an unreadable batch group cannot be taken over
                return True, _passed_over(ctx, number, "batch membership", exc)
        try:
            info = ctx.pc.pr_info(number, fresh=True)
            current_head = ctx.pc.branch_head(info)
        except Exception as exc:  # noqa: BLE001 -- an unreadable head cannot invalidate the saved approval
            return True, _passed_over(ctx, number, "commit", exc)
        return True, isinstance(current_head, str) and bool(current_head) and current_head != approved_head
    if status == "RESTING":
        try:
            info = ctx.pc.pr_info(selected["number"], fresh=True)
            return True, (
                ctx.pc.branch_head(info) != state.get("head")
                or time.time() >= (state.get("rest_until") or 0)
            )
        except Exception as exc:  # noqa: BLE001 -- a PR lookup failure cannot wake a resting resource
            return True, _passed_over(ctx, selected["number"], "commit", exc)
    return True, False


def _resting_claim_wake_satisfied(ctx, selected, snapshot):
    wakes = ("RESTING", "POLICY-HOLD", "STUCK", "MODEL-LIMIT", *getattr(ctx.pc, "RETRYABLE", ()))
    if ctx.external_entry in ("auto", "pick"):
        wakes = (*wakes, "AWAIT-HUMAN")
        if getattr(getattr(ctx.pc, "CFG", None), "land_mode", None) == "batch":
            wakes = (*wakes, "BATCH-READY")
    condition = (_record_value(snapshot, "wake_condition") or "").removeprefix(
        "status:"
    )
    config_park = condition == "NEEDS-PERSON" and _missing_capability_reason(
        _record_value(snapshot, "park_reason")
    )
    if (
        not isinstance(selected, dict)
        or selected.get("kind") != "pr"
        or _claim_lifecycle(snapshot) != "waiting"
        or (
            condition not in (*wakes, "NEEDS-PERSON", "WAITING-CI")
            and not config_park
            and not (condition == "AWAIT-HUMAN" and _has_approval_label(ctx, selected.get("pr")))
        )
        or _record_value(snapshot, "pending_effect")
    ):
        return False
    pr = selected.get("pr")
    if condition == "WAITING-CI" and isinstance(pr, dict) and _checks_finished_here(ctx, pr):
        return True
    allowed, satisfied = _wake_satisfied(ctx, selected, snapshot)
    return allowed and satisfied


def _route_candidate(ctx, kind, number) -> str:
    try:
        state, snapshot, resource = _read_candidate_claim(ctx, kind, number)
    except Exception as exc:  # noqa: BLE001 -- unknown authority errors must not become an empty claim
        ctx.why = f"cannot read shared {kind} ownership: {str(exc)[:160]}"
        return "unresolved"
    prior = ctx.shared.selected or {}
    ctx.shared.selected = {
        **(prior if prior.get("kind") == kind and prior.get("number") == number else {}),
        "route": state,
        "kind": kind,
        "number": number,
        "snapshot": snapshot,
        "resource": resource,
    }
    if kind == "issue":
        ctx.shared.issue_number, ctx.shared.issue_snapshot = number, snapshot
    else:
        ctx.shared.pr_number, ctx.shared.pr_snapshot = number, snapshot
    return state


def _explicit_issue_pick_outcome(ctx, number, route):
    if route in ("ready", "stale"):
        return "picked"
    if route == "unrestorable":
        if not getattr(ctx, "why", ""):
            ctx.why = f"issue #{number} has a checkpoint that could not be verified for recovery"
        return "unresolved"
    if route == "unresolved":
        if not getattr(ctx, "why", ""):
            ctx.why = f"could not resolve issue #{number} ownership"
        return "unresolved"
    if route != "unavailable":
        return "error"

    snapshot = ctx.shared.issue_snapshot
    lifecycle = _claim_lifecycle(snapshot)
    condition = _record_value(snapshot, "wake_condition") or ""
    if lifecycle == "waiting" and re.fullmatch(r"build-error-until:([1-9][0-9]*)", condition):
        ctx.why = f"issue #{number} is waiting for its shared retry cooldown"
        return "unavailable"
    if lifecycle in _LIVE_CLAIM_LIFECYCLES:
        if _record_value(snapshot, "pending_effect"):
            ctx.why = f"issue #{number} has a pending provider effect that must be reconciled"
            return "unresolved"
        return "unavailable"
    # Preserve the existing error path for completed claims and other known,
    # non-recoverable states. They are not evidence of a competing live owner.
    return "error"


def shared_select(ctx, args):
    if ctx.pc.STOPFILE.exists():
        ctx.why = "STOP file"
        return "error"
    if ctx.external_entry == "issue" and ctx.pc.NO_BUILD.exists():
        ctx.why = "issue building is paused on this host"
        return "build_disabled"
    try:
        _register_environment(ctx)
        selected = _choose(ctx)
    except Exception as exc:  # noqa: BLE001 -- list failure or authority transport fault is not an empty queue
        details = str(exc)[:160]
        if not _read_only_observer(ctx):
            try:
                _authority(ctx).interrupt_observations()
            except Exception as reset_exc:  # noqa: BLE001 -- preserve selection failure if best-effort reset also fails
                details += f"; stale observation reset failed: {str(reset_exc)[:96]}"
        ctx.why = f"shared selection could not read current repository state: {details}"
        return "error"
    validate_runner = getattr(ctx.pc, "shared_validate_runner", None)
    if callable(validate_runner) and not ctx.pc.DRY and ctx.external_entry != "land" and (
        selected is not None or ctx.external_entry in ("auto", "scout")
    ):
        try:
            validate_runner()
        except RuntimeError as exc:
            ctx.why = f"host cannot run a shared worker: {exc}"
            ctx.pc.log(ctx.why)
            return "error"
    if selected is None:
        if ctx.external_entry == "resume":
            return "build_disabled"
        return "none"
    ctx.shared.selected = selected
    kind, number = selected["kind"], selected["number"]
    if kind == "issue":
        ctx.shared.issue = selected.get("issue")
        if selected.get("issue"):
            selected["branch"] = _issue_branch(selected["issue"])
        return "issue"
    ctx.shared.candidate_pr = selected.get("pr")
    # An ordinary PR selection must not reclaim a parked continuation. Explicit run/land and resume are deliberate.
    status = _route_candidate(ctx, "pr", number)
    snapshot = ctx.shared.pr_snapshot
    if status == "stale":
        return "stale"
    skip_candidate = status == "unavailable"
    if snapshot is not None and _claim_lifecycle(snapshot) == "waiting":
        try:
            saved_state = _local_save(ctx, number) or {}
        except AttributeError:
            saved_state = {}
        if mismatch := claim_status_mismatch(
            snapshot, saved_state, number, getattr(ctx.pc, "FLOW", None)
        ):
            ctx.why = mismatch
            if selected.get("requested") or ctx.external_entry == "resume":
                return "build_disabled"
            skip_candidate = True
    if (
        status == "ready"
        and snapshot is not None
        and _claim_lifecycle(snapshot) == "waiting"
        and ctx.external_entry != "resume"
        and not selected.get("requested")
        and not _resting_claim_wake_satisfied(ctx, selected, snapshot)
    ):
        skip_candidate = True
    if status == "unavailable":
        if selected.get("requested"):
            return "error"
    if skip_candidate and not selected.get("requested"):
        # Reuse the ranked list and read ownership only for later candidates.
        candidate_prs = getattr(ctx.shared, "candidate_prs", ())
        next_index = next(
            (
                index + 1
                for index, candidate in enumerate(candidate_prs)
                if candidate["number"] == number
            ),
            len(candidate_prs),
        )
        for candidate in candidate_prs[next_index:]:
            next_selected = {
                "kind": "pr",
                "number": candidate["number"],
                "pr": candidate,
                "requested": False,
            }
            ctx.shared.selected = next_selected
            ctx.shared.candidate_pr = candidate
            status = _route_candidate(ctx, "pr", candidate["number"])
            snapshot = ctx.shared.pr_snapshot
            if status == "unavailable":
                continue
            if status == "unresolved":
                return "error"
            if status == "stale":
                return "stale"
            if status != "ready":
                return "error"
            if (
                snapshot is not None
                and _claim_lifecycle(snapshot) == "waiting"
                and ctx.external_entry != "resume"
                and not _resting_claim_wake_satisfied(ctx, next_selected, snapshot)
            ):
                continue
            selected = next_selected
            number = candidate["number"]
            break
        else:
            ctx.shared.selected = None
            return "none"
    if status == "unresolved":
        return "error"
    if (
        snapshot is not None
        and _claim_lifecycle(snapshot) == "waiting"
        and ctx.external_entry != "resume"
        and not selected.get("requested")
        and not _resting_claim_wake_satisfied(ctx, selected, snapshot)
    ):
        return "none"
    if (
        snapshot is not None
        and _claim_lifecycle(snapshot) == "waiting"
        and ctx.external_entry == "resume"
        and not selected.get("requested")
    ):
        # A park whose wake is not due is not a failed claim; the claim step would only refuse it again.
        wake = _wake_satisfied(ctx, selected, snapshot)
        if not wake[1]:
            ctx.why = f"PR #{number} waits for {_record_value(snapshot, 'wake_condition') or 'its wake condition'}"
            return "build_disabled"
        ctx.shared.selected["wake"] = (snapshot, wake)
    return "pr"


def shared_pick_issue(ctx, args):
    selected = ctx.shared.selected or {}
    if ctx.pc.STOPFILE.exists() and _is_explicit_issue_request(ctx, selected):
        ctx.why = "STOP file"
        return "error"
    if ctx.pc.NO_BUILD.exists():
        if fallback := ctx.shared.candidate_pr:
            ctx.shared.selected = {"kind": "pr", "number": fallback["number"], "pr": fallback}
            return "pr_fallback"
        ctx.why = "issue building is paused on this host"
        return "build_disabled"
    if selected.get("kind") == "issue" and selected.get("requested"):
        number = selected.get("number")
        issue = ctx.pc.gh_json(
            "issue",
            "view",
            str(number),
            "-R",
            ctx.pc.REPO,
            "--json",
            "number,title,body,state,labels,assignees",
        )
        if issue.get("state") != "OPEN":
            ctx.why = f"issue #{number} is {issue.get('state')}"
            return "error"
        policy = _settings(ctx, "shared_pick_issue")
        blocked = set(policy.get("blocked_labels", getattr(ctx.pc, "BLOCK_LABELS", ())))
        names = _label_names(issue)
        if policy.get("dependency_managed_label", "status/dependency-managed") in names:
            blocked.discard(policy.get("dependency_blocked_label", "status/blocked-by-dependency"))
        blocked_names = names & blocked
        if blocked_names:
            ctx.why = f"issue #{number} has blocked label(s): {', '.join(sorted(blocked_names))}"
            return "error"
        ctx.shared.issue = issue
        route = _route_candidate(ctx, "issue", number)
        if route == "handoff_retry":
            details = _confirmed_handoff_retry(
                ctx, ctx.shared.issue_snapshot, automatic=False
            )
            if details is None:
                ctx.why = f"issue #{number} handoff recovery is not safely eligible"
                return "unresolved"
            ctx.shared.selected.update(
                handoff_retry=True,
                handoff_pr=details["pr"],
                branch=_record_value(ctx.shared.issue_snapshot, "owned_branch_ref").removeprefix("refs/heads/"),
            )
            ctx.shared.handoff_retry = True
            return "picked"
        branch, branch_status = _issue_branch_for_build(ctx, issue)
        if branch is None:
            ctx.why = branch_status.get("reason") or f"issue branch for issue #{number} is held or merged"
            return "unresolved"
        ctx.shared.selected["branch"] = branch
        return _explicit_issue_pick_outcome(ctx, number, route)
    issue = selected.get("issue")
    route = None
    if issue is None:
        prs = [row for row in _open_prs(ctx) if _pr_is_candidate(ctx, row)]
        previous_selected = ctx.shared.selected
        for candidate in _eligible_issues(ctx, prs):
            candidate_route = _route_candidate(ctx, "issue", candidate["number"])
            if candidate_route in ("unresolved", "unrestorable"):
                issue, route = candidate, candidate_route
                break
            if candidate_route not in ("ready", "stale", "handoff_retry"):
                continue
            if _has_repro(ctx, candidate):
                issue, route = candidate, candidate_route
                break
        if issue is None:
            ctx.shared.selected = previous_selected
            return "pr_fallback" if prs else "none_free"
        selected = ctx.shared.selected or selected
    number = issue.get("number")
    selected["branch"] = _issue_branch(issue)
    route = route or _route_candidate(ctx, "issue", number)
    ctx.shared.issue = issue
    if route == "handoff_retry":
        details = _confirmed_handoff_retry(
            ctx, ctx.shared.issue_snapshot, automatic=True
        )
        if details is None:
            ctx.why = f"issue #{number} handoff recovery is not safely eligible"
            return "unresolved"
        ctx.shared.selected.update(
            handoff_retry=True,
            handoff_pr=details["pr"],
            branch=_record_value(ctx.shared.issue_snapshot, "owned_branch_ref").removeprefix("refs/heads/"),
        )
        ctx.shared.handoff_retry = True
        return "picked"
    branch, branch_status = _issue_branch_for_build(ctx, issue)
    if branch is None:
        ctx.why = branch_status.get("reason") or f"issue branch for issue #{number} is held or merged"
        return "unresolved"
    ctx.shared.selected["branch"] = branch
    if route == "stale":
        return "picked"
    if route == "ready":
        return "picked"
    if route == "unresolved":
        if not ctx.why:
            ctx.why = f"could not resolve issue #{number} ownership"
        return "unresolved"
    if route in ("unavailable", "unrestorable"):
        if fallback := ctx.shared.candidate_pr:
            ctx.shared.selected = {"kind": "pr", "number": fallback["number"], "pr": fallback}
            return "pr_fallback"
        return "none_free"
    ctx.why = f"could not read issue #{number} ownership"
    return "unresolved"


def shared_candidate_reconcile(ctx, args):
    selected = ctx.shared.selected or {}
    if selected.get("kind") != "pr":
        ctx.why = "no eligible fallback PR"
        return "none"
    number = selected.get("number")
    try:
        status = _route_candidate(ctx, "pr", number)
        snapshot = ctx.shared.pr_snapshot
    except Exception as exc:  # noqa: BLE001 -- reconciliation spans provider and authority transports
        ctx.why = f"cannot reconcile PR #{number}: {str(exc)[:160]}"
        return "unresolved"
    if status == "stale":
        return "stale"
    if status != "ready":
        return "none" if status == "unavailable" else "unresolved"
    pending = (
        _record_value(snapshot, "pending_effect") if snapshot is not None else None
    )
    handoff = (
        _record_value(snapshot, "handoff_status") if snapshot is not None else None
    )
    if pending and not _reconcile_pending_effect(ctx, snapshot):
        ctx.why = f"PR #{number} shared operation is still unresolved"
        return "unresolved"
    if handoff in ("pending", "unknown", "transferring"):
        ctx.why = f"PR #{number} has an unresolved issue-to-PR handoff"
        return "unresolved"
    if pending:
        snapshot = _authority(ctx).read(snapshot.record.resource)
        if snapshot is None:
            ctx.why = f"PR #{number} disappeared during reconciliation"
            return "unresolved"
    ctx.shared.pr_snapshot = snapshot
    return "ready"


def _acquire(ctx, kind, number):
    if ctx.pc.STOPFILE.exists():
        return "error"
    selected = ctx.shared.selected or {"kind": kind, "number": number}
    resource = selected.get("resource") or _resource(ctx, kind, number)
    authority = _authority(ctx)
    old = selected.get("snapshot")
    cached = selected.get("wake")
    allow_released, wake_satisfied = (
        cached[1] if cached and cached[0] is old else _wake_satisfied(ctx, selected, old)
    )
    env_id, run_id = _run_identity(ctx)
    kwargs = {
        "expected_oid": getattr(old, "oid", None),
        "allow_released": allow_released,
        "wake_condition_satisfied": wake_satisfied,
        "claim_id_utc_ms": int(time.time() * 1000),
    }
    branch = selected.get("branch")
    if kind == "issue" and old is not None and _limit_park(ctx, old):
        bound = _record_value(old, "owned_branch_ref")
        if bound and bound.startswith("refs/heads/"):
            branch = selected["branch"] = bound.removeprefix("refs/heads/")
    if kind == "pr":
        info = ctx.pc.pr_info(number, fresh=True)
        if info.get("state") != "OPEN" or not ctx.pc.is_our_author((info.get("author") or {}).get("login")):
            ctx.why = f"PR #{number} must be open and owned by a configured author"
            return "error"
        stacked = None if info.get("isCrossRepository") is not False else _stacked_reason(ctx, info)
        if stacked:
            ctx.why = f"PR #{number} is {stacked}"
            return "error"
        if info.get("isCrossRepository") is not False:
            ctx.why = f"PR #{number} must have a same-repository head and target {ctx.pc.CFG.branch}"
            return "error"
        if not info.get("headRefName") or (branch and branch != info["headRefName"]):
            ctx.why = f"could not confirm the selected head branch for PR #{number}"
            return "error"
        branch = selected["branch"] = info["headRefName"]
        ctx.info = info
    if branch:
        kwargs["owned_branch_ref"] = f"refs/heads/{branch}"
    try:
        snapshot = authority.acquire(resource, env_id, run_id, **kwargs)
    except Exception as exc:  # noqa: BLE001 -- authority CAS may fail ambiguously across transports
        # A CAS conflict is normal scheduling contention; unknown outcomes are read and reconciled before retry.
        try:
            current = authority.read(resource)
        except Exception:  # noqa: BLE001 -- a failed read-back leaves acquisition outcome unknown
            ctx.why = f"shared {kind} claim outcome is unknown: {str(exc)[:120]}"
            return "error"
        if current is not None and _generation(current) != _generation(old):
            ctx.why = f"{kind} #{number} was claimed by another worker"
            return "unavailable"
        ctx.why = f"shared {kind} claim failed: {str(exc)[:160]}"
        return "error"
    if kind == "issue":
        ctx.shared.issue_snapshot = snapshot
        ctx.shared.issue_number = number
    else:
        ctx.shared.pr_snapshot = snapshot
        ctx.shared.pr_number = number
    ctx.shared.selected = {
        **selected,
        "kind": kind,
        "number": number,
        "resource": resource,
        "snapshot": snapshot,
        "fresh": True,
    }
    if getattr(ctx, "why", "").endswith(" was claimed by another worker"):
        ctx.why = ""
    return "acquired"


def shared_claim(ctx, args):
    selected = ctx.shared.selected or {}
    if ctx.pc.STOPFILE.exists() and _is_explicit_issue_request(ctx, selected):
        ctx.why = "STOP file"
        return "error"
    kind, number = _kind(ctx, selected), _number(ctx, selected)
    if kind == "issue" and ctx.pc.NO_BUILD.exists():
        ctx.why = "issue building was paused before claiming the issue"
        return "retry_selection" if ctx.shared.candidate_pr else "build_disabled"
    if selected.get("route") == "stale":
        return "stale"
    if kind not in ("issue", "pr") or number is None:
        ctx.why = "shared claim has no selected resource"
        return "error"
    if kind == "issue":
        try:
            open_blockers = _open_native_blocker_count(_native_dependency_counts(ctx), number)
        except Exception as exc:  # noqa: BLE001 -- a fresh dependency read is required before any issue claim
            ctx.why = f"issue #{number} native dependencies could not be verified; retry selection: {str(exc)[:140]}"
            return "error"
        if open_blockers:
            ctx.why = f"issue #{number} still has {open_blockers} open native blocker(s)"
            return "error"
    if ctx.pc.DRY:
        env_id, run_id = _run_identity(ctx)
        resource = _resource(ctx, kind, number)
        fake_record = SimpleNamespace(
            resource=resource,
            generation=f"dry-{uuid.uuid4()}",
            run_id=run_id,
            environment_id=env_id,
            lifecycle="active",
        )
        snapshot = SimpleNamespace(record=fake_record, oid=None, ref="dry")
        if kind == "issue":
            ctx.shared.issue_snapshot, ctx.shared.issue_number = snapshot, number
        else:
            ctx.shared.pr_snapshot, ctx.shared.pr_number = snapshot, number
        ctx.shared.selected = {
            **selected,
            "snapshot": snapshot,
            "resource": resource,
            "fresh": True,
        }
        return "issue_acquired" if kind == "issue" else "pr_acquired"
    try:
        result = _acquire(ctx, kind, number)
    except Exception as exc:  # noqa: BLE001 -- claim storage and transport failures become an explicit error outcome
        ctx.why = f"shared claim failed: {str(exc)[:160]}"
        return "error"
    if result == "unavailable":
        candidate_prs = getattr(ctx.shared, "candidate_prs", ())
        if kind != "pr" or selected.get("requested") or ctx.external_entry == "resume" or not candidate_prs:
            return result
        next_index = next(
            (
                index + 1
                for index, candidate in enumerate(candidate_prs)
                if candidate["number"] == number
            ),
            len(candidate_prs),
        )
        for candidate in candidate_prs[next_index:]:
            next_selected = {
                "kind": "pr",
                "number": candidate["number"],
                "pr": candidate,
                "requested": False,
            }
            ctx.shared.selected = next_selected
            ctx.shared.candidate_pr = candidate
            status = _route_candidate(ctx, "pr", candidate["number"])
            snapshot = ctx.shared.pr_snapshot
            if status == "unavailable":
                continue
            if status == "unresolved":
                return "error"
            if status == "stale":
                return "stale"
            if status != "ready":
                return "error"
            if (
                snapshot is not None
                and _claim_lifecycle(snapshot) == "waiting"
                and not _resting_claim_wake_satisfied(ctx, next_selected, snapshot)
            ):
                continue
            try:
                result = _acquire(ctx, "pr", candidate["number"])
            except Exception as exc:  # noqa: BLE001 -- claim storage and transport failures become an explicit error outcome
                ctx.why = f"shared claim failed: {str(exc)[:160]}"
                return "error"
            if result == "unavailable":
                continue
            if result != "acquired":
                return "error"
            return "pr_acquired"
        return result
    if result != "acquired":
        return "error"
    return "issue_acquired" if kind == "issue" else "pr_acquired"


def _verify_handler(ctx, kind):
    if ctx.pc.DRY:
        ok = _verify(ctx, kind, delay=False)
    else:
        ok = _verify(ctx, kind, delay=True)
    if ok is None:
        return "error"
    if ok == "capacity_full":
        return "capacity_full"
    if ok == "handoff_capacity":
        return "capacity_full"
    return "verified" if ok else "lost"


def _release_issue_after_intake_check(ctx, number, reason, outcome="lost"):
    owner = getattr(ctx.shared, "owner", None)
    if owner is None:
        ctx.why = reason
        return "error"
    try:
        if owner.supervisor is not None:
            owner.supervisor.release()
        owner.authority.release(owner.resource, owner.generation, owner.run_id, stage="dependency-intake")
    except Exception as exc:  # noqa: BLE001 -- a failed conditional release must not start issue work
        ctx.why = f"{reason}; shared issue claim could not be released: {str(exc)[:120]}"
        event = place_log.UNCONFIRMED if isinstance(exc, (OSError, RefStoreError)) else place_log.STILL_HELD
        place_log.note(ctx.pc, "issue", number, event, ctx.why)
        return "error"
    place_log.note(ctx.pc, "issue", number, place_log.GAVE_BACK, reason)
    _deactivate(ctx)
    ctx.why = reason
    return outcome


def _reconcile_dependency_readiness(ctx):
    handoff_retry = (ctx.shared.selected or {}).get("handoff_retry")
    number = ctx.shared.issue_number
    if type(number) is not int:
        ctx.why = "verified issue claim has no issue number"
        return "error"
    policy = _settings(ctx, "shared_pick_issue")
    try:
        client = ctx.pc.gh_client()
        read_issue = getattr(client, "issue", None)
        if not callable(read_issue):
            raise SharedStepError("GitHub client cannot re-read issue readiness")
        issue = read_issue(number, max_age=0)
        if not isinstance(issue, dict) or issue.get("number") != number:
            raise SharedStepError("GitHub returned an invalid issue readiness record")
        if issue.get("state") != "OPEN":
            return _release_issue_after_intake_check(ctx, number, f"issue #{number} is no longer open")
        open_blockers = _open_native_blocker_count(_native_dependency_counts(ctx), number)
    except Exception as exc:  # noqa: BLE001 -- no issue worker starts without fresh dependency and issue state
        reason = f"issue #{number} readiness could not be verified; retry selection: {str(exc)[:140]}"
        return _release_issue_after_intake_check(ctx, number, reason, outcome="error")
    if open_blockers:
        return _release_issue_after_intake_check(
            ctx, number, f"issue #{number} acquired an open native blocker before work started"
        )

    names = _label_names(issue)
    managed_label = policy.get("dependency_managed_label", "status/dependency-managed")
    dependency_blocked_label = policy.get("dependency_blocked_label", "status/blocked-by-dependency")
    managed = managed_label in names
    readiness_managed = managed and dependency_blocked_label in names
    blocked = set(policy.get("blocked_labels", getattr(ctx.pc, "BLOCK_LABELS", ()))) & names
    dependency_blocked_is_general_hold = any(
        label.casefold() == dependency_blocked_label.casefold()
        for label in policy.get("blocked_labels", getattr(ctx.pc, "BLOCK_LABELS", ()))
    )
    if managed and not dependency_blocked_is_general_hold:
        blocked.discard(dependency_blocked_label)
    if blocked:
        return _release_issue_after_intake_check(
            ctx, number, f"issue #{number} has manual hold label(s): {', '.join(sorted(blocked))}"
        )
    if policy.get("exclude_assigned", True) and issue.get("assignees"):
        return _release_issue_after_intake_check(ctx, number, f"issue #{number} was assigned before work started")
    if not handoff_retry:
        try:
            active_pr = next((pr for pr in _open_prs(ctx)
                              if number in _linked_issue_numbers(ctx, pr, require_repository=True)), None)
        except Exception as exc:  # noqa: BLE001 -- an unreadable PR list cannot establish exclusive issue work
            reason = f"issue #{number} active PR ownership could not be verified: {str(exc)[:140]}"
            return _release_issue_after_intake_check(ctx, number, reason, outcome="error")
        if active_pr:
            return _release_issue_after_intake_check(
                ctx, number, f"issue #{number} already has active PR #{active_pr['number']}"
            )

    if readiness_managed:
        add = "status/ready-for-agent" not in names
        remove = dependency_blocked_label in names
        if add or remove:
            if getattr(ctx.pc, "DRY", False):
                return "verified"
            command = ["gh", "issue", "edit", str(number), "-R", ctx.pc.REPO]
            if add:
                command.extend(("--add-label", "status/ready-for-agent"))
            if remove:
                command.extend(("--remove-label", dependency_blocked_label))
            try:
                ctx.pc.sh(*command, check=True)
            except Exception as exc:  # noqa: BLE001 -- readiness writes use the current verified issue publisher
                ctx.why = f"issue #{number} readiness label reconciliation failed: {str(exc)[:140]}"
                return "error"
    return "verified"


def shared_issue_verify(ctx, args):
    result = _verify_handler(ctx, "issue")
    return _reconcile_dependency_readiness(ctx) if result == "verified" else result


def shared_pr_verify(ctx, args):
    return _verify_handler(ctx, "pr")


def _restore(ctx, kind):
    if not ctx.shared.verified or ctx.shared.owner is None:
        ctx.why = "checkpoint restore refused before current claim verification"
        return "invalid_or_unavailable"
    snapshot = ctx.shared.owner.snapshot
    if ctx.pc.DRY:
        return "none"
    try:
        import shared_checkpoint
    except ImportError:
        # The checkpoint service is optional until the split runtime supplies it. Existing local state remains usable.
        return "none"
    restore = getattr(shared_checkpoint, "restore_for_resource", None)
    if callable(restore):
        try:
            checkpoint_settings = (
                ((ctx.shared.workflow or {}).get("parallel_services") or {}).get(
                    "checkpoint"
                )
                or {}
            )
            result = restore(
                ctx.shared.owner.authority,
                snapshot,
                ctx.shared.owner.resource,
                ctx.pc.WORK
                / ("issues" if kind == "issue" else "prs")
                / str(ctx.shared.owner.number),
                worktree_root=ctx.pc.WT_ROOT,
                exclusions=checkpoint_settings.get("exclusions") or (),
                max_file_bytes=int(checkpoint_settings.get("max_file_bytes", 8 * 1024 * 1024)),
                max_total_bytes=int(checkpoint_settings.get("max_total_bytes", 64 * 1024 * 1024)),
            )
        except Exception as exc:  # noqa: BLE001 -- checkpoint archives and storage adapters can fail arbitrarily
            ctx.why = f"shared {kind} checkpoint restore failed: {str(exc)[:160]}"
            return "invalid_or_unavailable"
        if result is None:
            return "none"
        workflow_state = result.manifest.get("workflow_state") or {}
        if not isinstance(workflow_state, dict):
            ctx.why = "checkpoint workflow state is malformed"
            return "invalid_or_unavailable"
        if workflow_state.get("node") and workflow_state["node"] != result.manifest.get("stage"):
            ctx.why = "checkpoint stage does not match its workflow state"
            return "invalid_or_unavailable"
        ctx.shared.restored_checkpoint = result
        ctx.shared.restored_state = dict(workflow_state)
        ctx.shared.restored_stage = result.manifest.get("stage")
        ctx.shared.restored_head = workflow_state.get("head")
        ctx.shared.gate_evidence = dict(workflow_state.get("gate_evidence") or {})
        counts = workflow_state.get("counts")
        saved_state = workflow_state.get("saved_state")
        restart_statuses = ("RESTING", *getattr(ctx.pc, "RETRYABLE", ()))
        if (
            kind == "pr"
            and isinstance(saved_state, dict)
            and saved_state.get("status") in restart_statuses
        ):
            ctx.counts.clear()
        elif isinstance(counts, dict):
            for name, value in counts.items():
                if isinstance(name, str) and type(value) is int and abs(value) <= 1_000_000:
                    ctx.counts[name] = value
        if isinstance(ctx.shared.restored_head, str) and ctx.shared.restored_head:
            ctx.head = ctx.shared.restored_head
            ctx.first_head = ctx.shared.restored_head
        if kind == "issue" and isinstance(workflow_state.get("issue"), dict):
            issue_state = dict(workflow_state["issue"])
            if issue_state.get("number") == ctx.shared.owner.number:
                ctx.shared.issue = issue_state
        if kind == "pr" and isinstance(workflow_state.get("pull_request"), dict):
            pr_state = dict(workflow_state["pull_request"])
            if pr_state.get("number") == ctx.shared.owner.number:
                ctx.shared.pr = pr_state
        return "restored"
    return "none"


def shared_restore(ctx, args):
    owner = ctx.shared.owner
    if owner is None or owner.kind not in ("issue", "pr"):
        ctx.why = "checkpoint restore requires an issue or PR claim"
        return "invalid_or_unavailable"
    return _restore(ctx, owner.kind)


def shared_pr_restore(ctx, args):
    return _restore(ctx, "pr")


def _linked_issue_resources(ctx, candidate, primary_issue):
    """Collect secondary issue identities from the PR verified for this handoff."""
    numbers = _linked_issue_numbers(ctx, candidate, require_repository=True)
    return tuple(
        _resource(ctx, "issue", value)
        for value in sorted(numbers - {primary_issue})
        if value > 0
    )


def shared_reconcile(ctx, args):
    owner = ctx.shared.owner
    if owner is None or not ctx.shared.verified:
        ctx.why = "resource reconciliation refused without verified ownership"
        return "unknown"
    try:
        if _record_value(owner.snapshot, "pending_effect") and not _reconcile_pending_effect(
            ctx, owner.snapshot
        ):
            ctx.why = "resource has a shared provider effect that is still unresolved"
            return "unknown"
        if owner.kind == "pr":
            info = ctx.pc.pr_info(owner.number, fresh=True)
            if info.get("state") != "OPEN":
                ctx.why = f"PR is {info.get('state')}"
                return "closed_or_merged"
            if _retarget_stacked(ctx, owner.number, info):
                info = ctx.pc.pr_info(owner.number, fresh=True)
            if not _targets_configured_base(ctx, info):
                ctx.why = f"PR #{owner.number} must have a same-repository head and target {ctx.pc.CFG.branch}"
                return "unknown"
            if not ctx.pc.is_our_author((info.get("author") or {}).get("login")):
                ctx.why = (
                    "outside contributor PR: the chain only works on configured authors"
                )
                return "unknown"
            ctx.info = info
            ctx.shared.resume_status = ctx.shared.resume_status or ctx.pc.state_path(
                owner.number
            )
            return "pr_ready"
        issue = ctx.pc.gh_json(
            "issue",
            "view",
            str(owner.number),
            "-R",
            ctx.pc.REPO,
            "--json",
            "number,title,body,state,labels,assignees",
        )
        if issue.get("state") != "OPEN":
            ctx.why = f"issue is {issue.get('state')}"
            return "closed_or_merged"
        pr = ctx.pc.shared_existing_issue_pr(owner.number)
        if pr:
            ctx.shared.candidate_pr = pr
            ctx.shared.pr = pr
            ctx.shared.selected = {
                "kind": "pr",
                "number": pr["number"],
                "pr": pr,
                "handoff": True,
            }
            return "issue_with_pr"
        if getattr(ctx.shared, "handoff_retry", False):
            ctx.why = (
                f"issue #{owner.number} no longer has a confirmed open PR; "
                "leaving the handoff parked instead of rebuilding"
            )
            return "unknown"
        head = ctx.pc.sh(
            "git", "-C", str(ctx.pc.CHECKOUT), "ls-remote", "--heads", "origin", check=True
        ).stdout
        branches = [
            name
            for name in re.findall(r"[0-9a-f]+\s+refs/heads/([^\s]+)", head)
            if not _reserved_branch(name)
        ]
        status_reader = getattr(ctx.pc, "issue_branch_statuses", None)
        status = status_reader([issue]).get(owner.number) if callable(status_reader) else None
        if status and status.get("merged"):
            ctx.why = status.get("reason") or (
                f"issue #{owner.number} has a merged issue branch; leaving it out of the build queue"
            )
            return "unknown"
        bound_ref = getattr(owner.snapshot.record, "owned_branch_ref", None)
        bound_branch = bound_ref.removeprefix("refs/heads/") if bound_ref else None
        branch = bound_branch if bound_branch in branches else next(
            (
                row["branch"]
                for row in issue_branches.remote_issue_branches(head, {owner.number: "OPEN"})
                if row["branch"] in branches
            ),
            None,
        )
        if branch:
            if branch != bound_branch:
                if status and status.get("held"):
                    ctx.why = status.get("reason") or f"issue #{owner.number} still has a held issue branch"
                    return "unknown"
                branch_status = next(
                    (row for row in (status or {}).get("branches", []) if row.get("branch") == branch), None
                )
                if branch_status is None:
                    ctx.why = f"issue branch {branch} is not bound to the current claim"
                    return "unknown"
                if branch_status.get("held") or branch_status.get("merged"):
                    ctx.why = branch_status.get("reason") or f"issue branch {branch} is still held"
                    return "unknown"
                ctx.shared.issue = issue
                return "issue_without_pr"
            ctx.shared.existing_branch = branch
            reconciler = getattr(ctx.pc, "reconcile_issue_branch", None)
            if not callable(reconciler):
                ctx.why = f"issue branch {branch} exists without a read-only reconciler"
                return "unknown"
            found = reconciler(owner.number, branch)
            if found:
                if found.get("closed"):
                    ctx.why = f"issue branch {branch} already has a closed or merged PR; no second draft will be created"
                    return "unknown"
                if found.get("no_pr"):
                    ctx.shared.issue = {**issue, "branch": branch}
                    state = dict(getattr(ctx.shared, "restored_state", None) or {})
                    state.setdefault("issue", {})
                    state["issue"].update(number=owner.number, branch=branch)
                    ctx.shared.restored_state = state
                    return "issue_without_pr"
                ctx.shared.candidate_pr = found
                ctx.shared.pr = found
                ctx.shared.selected = {
                    "kind": "pr",
                    "number": found["number"],
                    "pr": found,
                    "handoff": True,
                }
                return "issue_with_pr"
            ctx.why = f"issue branch {branch} could not be reconciled"
            return "unknown"
        ctx.shared.issue = issue
        return "issue_without_pr"
    except Exception as exc:  # noqa: BLE001 -- issue/PR reconciliation spans provider and authority transports
        ctx.why = f"issue/PR reconciliation failed: {str(exc)[:160]}"
        return "unknown"


def shared_pr_reconcile(ctx, args):
    return shared_reconcile(ctx, args)


def _saved_issue_state(ctx, number, status):
    """The matching issue state saved by `build_issue`; finish() stores its reason and retry time there."""
    work = getattr(ctx.pc, "WORK", None)
    if work is None:
        return {}
    try:
        state = json.loads((Path(work) / "issues" / str(number) / "STATE.json").read_text())
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) and state.get("status") == status else {}


def shared_build(ctx, args):
    owner = ctx.shared.owner
    if not ctx.shared.verified or owner is None or owner.kind != "issue":
        ctx.why = "issue build refused without a verified issue claim"
        return "retry"
    if ctx.pc.STOPFILE.exists() or ctx.pc.NO_BUILD.exists():
        ctx.why = "STOP or NO-BUILD became active before issue build"
        return "retry"
    try:
        restored = getattr(ctx.shared, "restored_checkpoint", None)
        result = ctx.pc.build_issue(
            owner.number,
            ctx.a,
            restore_worktree=getattr(restored, "worktree", None),
            restore_state=getattr(ctx.shared, "restored_state", None),
        )
    except Exception as exc:  # noqa: BLE001 -- builder and agent adapters can raise arbitrary execution errors
        ctx.why = f"issue builder failed safely: {str(exc)[:160]}"
        return "retry"
    if result == "CLOSED":
        ctx.why = "issue resolved during pre-build review"
        return "closed"
    if result == "BUILD-ERROR":
        saved = _saved_issue_state(ctx, owner.number, result)
        now = time.time()
        saved_retry_at = saved.get("retry_at")
        ctx.shared.build_error_retry_at = (
            int(saved_retry_at + 0.999)
            if type(saved_retry_at) in (int, float) and math.isfinite(saved_retry_at) and saved_retry_at > 0
            else int(now) + ctx.pc.BUILD_ERROR_COOLDOWN + 1
        )
        ctx.why = (str(saved.get("why") or "")
                   or "issue review or builder could not start; retry after the cooldown")
        return "build_error"
    if isinstance(result, dict) and type(result.get("wait_pr")) is int:
        ctx.shared.preflight_wait_pr = result["wait_pr"]
        ctx.why = f"pre-build review found related PR #{result['wait_pr']}"
        return "wait_pr"
    if isinstance(result, dict) and type(result.get("pr")) is int:
        number = result["pr"]
        ctx.shared.selected = {
            "kind": "pr",
            "number": number,
            "handoff": True,
            "branch": result.get("branch"),
            "issue": owner.number,
        }
        ctx.shared.pr_number = number
        return "pr_opened"
    if isinstance(result, str) and result.startswith("PR-OPENED:"):
        number = int(result.split(":", 1)[1])
        ctx.shared.selected = {
            "kind": "pr",
            "number": number,
            "handoff": True,
            "issue": owner.number,
        }
        ctx.shared.pr_number = number
        return "pr_opened"
    saved = _saved_issue_state(ctx, owner.number, result)
    ctx.why = str(saved.get("why") or "") or str(result or "issue builder did not open a PR")
    return "failed"


def shared_handoff(ctx, args):
    issue_owner = ctx.shared.owner
    selected = ctx.shared.selected or {}
    number = selected.get("number")
    if issue_owner is None or issue_owner.kind != "issue" or not ctx.shared.verified:
        ctx.why = "issue-to-PR handoff refused without current issue ownership"
        return "error"
    if type(number) is not int:
        ctx.why = "issue-to-PR handoff has no PR identity"
        return "error"
    ctx.shared.issue_owner = issue_owner
    authority = _authority(ctx)
    handoff = getattr(authority, "begin_handoff", None)
    if not callable(handoff):
        ctx.why = "shared authority does not implement issue-to-PR handoff"
        return "error"
    try:
        pr_resource = _resource(ctx, "pr", number)
        if ctx.pc.STOPFILE.exists():
            ctx.why = "STOP file before issue-to-PR handoff"
            return "error"
        pr = ctx.pc.read_shared_issue_pr(issue_owner.number, number)
        current = authority.read(pr_resource)
        operation_id = f"handoff:{issue_owner.generation}:{number}"
        if current is not None and _claim_lifecycle(current) in ("claimed", "working"):
            join = getattr(authority, "link_issue_to_active_pr", None)
            if not callable(join):
                ctx.why = "shared authority cannot safely link an issue to an already-owned PR"
                return "conflict"
            operation_id = f"join:{issue_owner.generation}:{number}:{_generation(current)}"
            joined = join(
                issue_owner.resource,
                issue_owner.generation,
                issue_owner.run_id,
                pr_resource,
                pr_generation=_generation(current),
                pr_run_id=_record_value(current, "run_id"),
                pr_expected_oid=current.oid,
                operation_id=operation_id,
            )
            # Re-read both records. The returned value alone does not prove the
            # remote transaction survived a lost acknowledgement or a takeover.
            latest_issue = authority.read(issue_owner.resource)
            latest_pr = authority.read(pr_resource)
            issue_record = getattr(latest_issue, "record", None)
            pr_record = getattr(latest_pr, "record", None)
            if (
                issue_record is None
                or pr_record is None
                or issue_record.generation != issue_owner.generation
                or issue_record.run_id != issue_owner.run_id
                or _claim_lifecycle(latest_issue) != "released"
                or _record_value(latest_issue, "handoff_operation_id") != operation_id
                or _record_value(latest_issue, "handoff_resource") != pr_resource
                or _record_value(latest_issue, "handoff_status") != "complete"
                or pr_record.generation != _generation(current)
                or pr_record.run_id != _record_value(current, "run_id")
                or _claim_lifecycle(latest_pr) not in ("claimed", "working")
                or issue_owner.resource not in _record_value(latest_pr, "linked_resources", ())
                or pr_resource not in _record_value(latest_issue, "linked_resources", ())
                or not authority.verify(
                    pr_resource, pr_record.generation, pr_record.run_id
                )
            ):
                ctx.why = "active PR join could not be confirmed without changing its owner"
                return "error"
            ctx.shared.active_pr_join = joined
            ctx.shared.active_pr_join_issue = latest_issue
            ctx.shared.active_pr_join_pr = latest_pr
            ctx.shared.pr_number = number
            ctx.shared.selected = {
                **selected,
                "kind": "pr",
                "resource": pr_resource,
                "snapshot": latest_pr,
                "handoff": True,
                "joined_active": True,
            }
            return "pr_joined_active"
        if current is not None and _claim_lifecycle(current) not in (
            "released",
        ):
            ctx.why = f"PR #{number} is in {_claim_lifecycle(current)} state and cannot accept an issue handoff"
            return "conflict"
        linked_issues = _linked_issue_resources(ctx, pr, issue_owner.number)
        result = handoff(
            issue_owner.resource,
            issue_owner.generation,
            issue_owner.run_id,
            pr_resource,
            branch=pr["headRefName"],
            operation_id=operation_id,
            pr_expected_oid=getattr(current, "oid", None),
            allow_released_pr=current is not None
            and _claim_lifecycle(current) == "released",
            linked_issues=linked_issues,
        )
        if not result:
            ctx.why = f"issue-to-PR handoff for #{number} could not be established"
            return "conflict"
        skipped = tuple(getattr(result, "skipped_resources", ()) or ())
        ctx.shared.handoff_skipped_resources = skipped
        if skipped:
            log = getattr(ctx.pc, "log", None)
            if callable(log):
                skipped_numbers = ", ".join(
                    f"#{item.number}" for item in skipped if item.number is not None
                )
                log(
                    f"PR #{number} left live secondary issue owners unchanged; "
                    f"they will reconcile their link later: {skipped_numbers}"
                )
        ctx.shared.pr_snapshot = (
            result.pull_request if hasattr(result, "pull_request") else result
        )
        ctx.shared.pr_number = number
        ctx.shared.selected = {
            **selected,
            "kind": "pr",
            "resource": pr_resource,
            "snapshot": result,
            "handoff": True,
        }
        ctx.shared.handoff = True
        return "pr_claim_established"
    except Exception as exc:  # noqa: BLE001 -- handoff CAS and provider publication may fail ambiguously
        ctx.why = f"issue-to-PR handoff outcome is unresolved: {str(exc)[:160]}"
        return "error"


def shared_join_active_pr(ctx, args):
    """Stop the secondary issue worker after its atomic link to a live PR is confirmed."""
    owner = ctx.shared.owner
    issue_snapshot = getattr(ctx.shared, "active_pr_join_issue", None)
    pr_snapshot = getattr(ctx.shared, "active_pr_join_pr", None)
    if (
        owner is None
        or owner.kind != "issue"
        or not ctx.shared.verified
        or getattr(ctx.shared, "active_pr_join", None) is None
        or issue_snapshot is None
        or pr_snapshot is None
        or _claim_lifecycle(issue_snapshot) != "released"
        or owner.generation != _generation(issue_snapshot)
        or issue_snapshot.record.resource != owner.resource
        or pr_snapshot.record.resource.kind.value != "pr"
    ):
        ctx.why = "active PR join stop refused without a confirmed released issue claim"
        return "error"
    self_number = owner.number
    pr_number = ctx.shared.pr_number
    _deactivate(ctx)
    ctx.shared.issue_owner = None
    place_log.note(ctx.pc, "issue", self_number, place_log.GAVE_BACK, f"the work continues on PR #{pr_number}")
    ctx.pc.log(
        f"issue #{self_number} linked to active PR #{pr_number}; the existing PR owner continues"
    )
    return "joined"


def shared_handoff_verify(ctx, args):
    if hasattr(ctx.shared.pr_snapshot, "pull_request"):
        ctx.shared.pr_snapshot = ctx.shared.pr_snapshot.pull_request
    return _verify_handler(ctx, "pr")


def shared_handoff_restore(ctx, args):
    return _restore(ctx, "pr")


def shared_release_issue(ctx, args):
    current_owner = ctx.shared.owner
    owner = getattr(ctx.shared, "issue_owner", None)
    if owner is None and current_owner is not None and current_owner.kind == "issue":
        owner = current_owner
    if (
        owner is None
        or owner.kind != "issue"
        or not ctx.shared.handoff
        or current_owner is None
        or current_owner.kind != "pr"
        or not ctx.shared.verified
    ):
        ctx.why = "issue claim release refused before verified PR handoff"
        if owner is not None and owner.kind == "issue":
            place_log.note(ctx.pc, "issue", owner.number, place_log.STILL_HELD, ctx.why)
        return "error"
    pr_owner = ctx.shared.pr_snapshot
    try:
        authority = _authority(ctx)
        verified = authority.verify(
            pr_owner.record.resource,
            _generation(pr_owner),
            _record_value(pr_owner, "run_id"),
        )
    except Exception as exc:  # noqa: BLE001 -- verification does not release the issue claim
        ctx.why = f"PR ownership could not be verified before issue release: {str(exc)[:160]}"
        place_log.note(ctx.pc, "issue", owner.number, place_log.STILL_HELD, ctx.why)
        return "error"
    if not verified:
        ctx.why = "PR ownership changed before issue release"
        place_log.note(ctx.pc, "issue", owner.number, place_log.STILL_HELD, ctx.why)
        return "error"
    try:
        completed = authority.complete_handoff(
            owner.resource,
            owner.generation,
            owner.run_id,
            pr_owner.record.resource,
            _generation(pr_owner),
            operation_id=(
                getattr(pr_owner.record, "handoff_operation_id", None)
                or f"handoff:{owner.generation}:{ctx.shared.pr_number}"
            ),
        )
    except Exception as exc:  # noqa: BLE001 -- handoff failure leaves the issue claim held
        ctx.why = f"issue claim release after handoff failed: {str(exc)[:160]}"
        event = place_log.UNCONFIRMED if isinstance(exc, (OSError, RefStoreError)) else place_log.STILL_HELD
        place_log.note(ctx.pc, "issue", owner.number, event, ctx.why)
        return "error"
    place_log.note(ctx.pc, "issue", owner.number, place_log.GAVE_BACK,
                   f"the work continues on PR #{ctx.shared.pr_number}")
    try:
        _deactivate(ctx)
        ctx.shared.issue_owner = None
        verified_pr = (
            completed.pull_request
            if hasattr(completed, "pull_request")
            else completed
        )
        _activate(ctx, "pr", ctx.shared.pr_number, verified_pr)
        ctx.shared.pr_snapshot = verified_pr
        ctx.pr = ctx.shared.pr_number
        ctx.shared.selected = {
            "kind": "pr",
            "number": ctx.pr,
            "snapshot": verified_pr,
            "resource": verified_pr.record.resource,
        }
        return "released"
    except Exception as exc:  # noqa: BLE001 -- release and receipt verification use remote authority transports
        ctx.why = f"issue claim released but PR activation after handoff failed: {str(exc)[:160]}"
        return "error"


def shared_recover(ctx, args):
    selected = ctx.shared.selected or {}
    kind, number = _kind(ctx, selected), _number(ctx, selected)
    observation = ctx.shared.stale_observation
    if kind not in ("issue", "pr") or number is None or observation is None:
        ctx.why = "stale ownership has no exact observed generation"
        return "unsafe_or_unavailable"
    if ctx.pc.STOPFILE.exists():
        ctx.why = "STOP file before stale-owner takeover"
        return "unsafe_or_unavailable"
    if kind == "issue" and ctx.pc.NO_BUILD.exists():
        ctx.why = "issue building was paused before stale-owner takeover"
        return "unsafe_or_unavailable"
    authority = _authority(ctx)
    environment_id, run_id = _run_identity(ctx)
    takeover_started = False
    try:
        current = authority.read(_resource(ctx, kind, number))
        if current is None or _generation(current) != getattr(observation, "generation", None):
            ctx.why = "stale generation changed before recovery"
            return "unsafe_or_unavailable"
        if _record_value(current, "pending_effect"):
            if not _reconcile_pending_effect(ctx, current):
                ctx.why = "stale owner has an unconfirmed provider effect"
                return "unsafe_or_unavailable"
            # Reconciliation advances the state ref, so the previous observation is no longer an exact CAS input.
            ctx.shared.stale_observation = None
            ctx.why = "pending provider effect was reconciled; stale observation restarted on the new revision"
            return "unsafe_or_unavailable"
        if not _can_restore_claim(ctx, current):
            return "unsafe_or_unavailable"
        takeover_started = True
        snapshot = authority.takeover(
            _resource(ctx, kind, number),
            observation,
            environment_id,
            run_id,
            claim_id_utc_ms=int(time.time() * 1000),
        )
        if kind == "issue":
            ctx.shared.issue_snapshot, ctx.shared.issue_number = snapshot, number
        else:
            ctx.shared.pr_snapshot, ctx.shared.pr_number = snapshot, number
        ctx.shared.selected = {
            **selected,
            "snapshot": snapshot,
            "resource": snapshot.record.resource,
            "takeover": True,
        }
        ctx.shared.stale_observation = None
        place_log.note(ctx.pc, kind, number, place_log.TAKEN_OVER, "the earlier run stopped sending signs of life")
        return kind
    except Exception as exc:  # noqa: BLE001 -- takeover CAS may fail ambiguously; retain the fail-closed outcome
        ctx.why = f"stale-owner takeover could not be confirmed: {str(exc)[:160]}"
        if takeover_started and isinstance(exc, (OSError, RefStoreError)):
            place_log.note(ctx.pc, kind, number, place_log.UNCONFIRMED, ctx.why)
        return "unsafe_or_unavailable"


def shared_scout(ctx, args):
    if ctx.pc.DRY or ctx.pc.STOPFILE.exists() or ctx.pc.NO_BUILD.exists():
        return "skipped"
    settings = _settings(ctx)
    workflow_cap = settings.get("max_issues_per_run", 5)
    requested_cap = getattr(ctx.a, "scout_max", None)
    max_issues = workflow_cap if requested_cap is None else min(workflow_cap, max(0, requested_cap))
    if max_issues == 0:
        return "skipped"
    authority = _authority(ctx)
    resource = _resource(ctx, "repository", None)
    try:
        prior = authority.read(resource)
        environment_id, run_id = _run_identity(ctx)
        if prior is not None and _claim_lifecycle(prior) in (
            "claimed",
            "working",
            "stale",
        ):
            observation = authority.observe_staleness(resource)
            if not _is_stale(observation):
                return "skipped"
            snapshot = authority.takeover(
                resource,
                observation,
                environment_id,
                run_id,
                claim_id_utc_ms=int(time.time() * 1000),
            )
        else:
            if prior is not None:
                match = re.fullmatch(
                    r"scout:(\d+)", str(_record_value(prior, "stage") or "")
                )
                interval = float(
                    settings.get("minimum_interval_seconds", 6 * 3600)
                )
                if match and time.time() - int(match.group(1)) / 1000 < interval:
                    return "skipped"
            snapshot = authority.acquire(
                resource,
                environment_id,
                run_id,
                expected_oid=getattr(prior, "oid", None),
                allow_released=prior is not None
                and _claim_lifecycle(prior) == "released",
                wake_condition_satisfied=prior is not None
                and _claim_lifecycle(prior) == "released",
                claim_id_utc_ms=int(time.time() * 1000),
            )
        if not authority.verify_after_delay(
            resource,
            _generation(snapshot),
            run_id,
            delay_seconds=ctx.shared.verification_delay or 10,
        ):
            return "skipped"
        _activate(ctx, "repository", None, snapshot)
        if ctx.pc.STOPFILE.exists() or ctx.pc.NO_BUILD.exists():
            return "skipped"
        # The workflow cap is the shared scheduler's policy. Pass it through the
        # legacy scout entry point without mutating this run's CLI arguments.
        scout_args = copy(ctx.a)
        scout_args.scout_max = max_issues
        ctx.shared.scout_result = ctx.pc.scout(scout_args)
        return "finished"
    except Exception as exc:  # noqa: BLE001 -- GitHub scout transport failures map to this explicit error outcome
        model_limit = getattr(ctx.pc, "ModelLimit", None)
        if isinstance(model_limit, type) and isinstance(exc, model_limit):
            raise
        ctx.why = f"shared scout failed safely: {str(exc)[:160]}"
        return "error"


def shared_screenshot_approval(ctx, args):
    try:
        from shared_approval import screenshot_decision
    except ImportError:
        return "human_required"
    return screenshot_decision(ctx, ctx.shared.config["approval"])


def _open_comment(ctx, saved, head, *, allow_pr_move=False):
    """Send a person's unanswered comment to the fixer. A new review would post new pictures, and the comment would be too old (#899)."""
    gate = saved.get("gate_head")
    if not saved.get("gate_at") or not gate:
        return False
    if gate != head:
        ctx.pc.fetch(ctx.info or ctx.pc.pr_info(ctx.pr))
        if not allow_pr_move and not ctx.pc.main_only_move(gate, head):
            return False
    kind, notes = ctx.pc.human_signal(ctx.pr, saved)
    if kind == "feedback":
        ctx.seed = Path(ctx.pc.prepare_shared_human_seed(ctx.pr, {**saved, "gate_head": head}, notes))
    return kind == "feedback"


def _needs_a_person(ctx, info):
    """The rule of chain_steps.mark_ready, for a route that skipped pr_open: changed screens or a breaking dependency (#920)."""
    screens = any(ctx.pc.UI_RE.search(row["path"]) for row in info["files"])
    return ctx.pc.classify_dependency_pr(info).needs_human or (screens and not ctx.a.vision_ok and not ctx.a.no_human)


def _read_change_kind(ctx):
    """Set what pr_open sets for the picture review and the question to a person, on a route that skips pr_open (#1255).
    False when it cannot be read: without it the run would land and ask nobody."""
    try:
        info = ctx.info or ctx.pc.pr_info(ctx.pr)
        screens = any(ctx.pc.UI_RE.search(row["path"]) for row in info["files"])
        dep = ctx.pc.classify_dependency_pr(info)
    except Exception as exc:  # noqa: BLE001 -- unreadable files or dependency: nothing lands on a guess
        ctx.why = f"cannot read the changed files or the kind of update of #{ctx.pr}: {type(exc).__name__} {str(exc)[:160]}"
        return False
    ctx.info, ctx.ui, ctx.dep, ctx.need_ui = info, screens, dep, screens and not ctx.a.vision_ok
    return True


def shared_resume_dispatch(ctx, args):
    route = _resume_route(ctx)
    if route == "resume_seed_check" and not _read_change_kind(ctx):
        return "unknown"
    return route


def _resume_route(ctx):
    if (
        not ctx.shared.verified
        or ctx.shared.owner is None
        or ctx.shared.owner.kind != "pr"
    ):
        ctx.why = "resume dispatch refused without verified PR ownership"
        return "unknown"
    if ctx.pc.STOPFILE.exists():
        ctx.why = "STOP file before resume dispatch"
        return "resume_stop_check"
    st_path = ctx.pc.state_path(ctx.pr)
    state = _local_save(ctx, ctx.pr)
    if state is None:
        ctx.why = "saved PR state is unreadable"
        return "unknown"
    restored = getattr(ctx.shared, "restored_state", {}) or {}
    restored_saved = restored.get("saved_state")
    if restored_saved is not None and not _valid_saved_state(ctx, ctx.pr, restored_saved):
        ctx.why = "shared checkpoint contains malformed saved PR state"
        return "unknown"
    restart_statuses = ("RESTING", *getattr(ctx.pc, "RETRYABLE", ()))
    if isinstance(restored_saved, dict) and (
        not state or restored_saved.get("status") in restart_statuses
    ):
        state = restored_saved
    counts = restored.get("counts")
    if state.get("status") in (*restart_statuses, "NEEDS-PERSON"):
        ctx.counts.clear()
    elif isinstance(counts, dict):
        for name, value in counts.items():
            if isinstance(name, str) and type(value) is int and abs(value) <= 1_000_000:
                ctx.counts[name] = value
    try:
        info = ctx.info or ctx.pc.pr_info(ctx.pr)
        current_head = ctx.pc.branch_head(info)
    except Exception as exc:  # noqa: BLE001 -- PR adapters may raise transport errors; uncertainty forbids resume
        ctx.why = f"cannot verify current PR head before restoring saved gate evidence: {str(exc)[:160]}"
        return "unknown"
    if not isinstance(current_head, str) or not current_head:
        ctx.why = "current PR head is unavailable; saved gate evidence cannot be resumed"
        return "unknown"
    ctx.head = current_head
    ctx.first_head = current_head
    checkpoint_head = state.get("gate_head") or state.get("head") or restored.get("head")
    gate_statuses = {"AWAIT-HUMAN", "WAITING-CI", "READY", "BATCH-READY", "LAND-STOPPED"}
    if state.get("status") in gate_statuses and (
        not checkpoint_head or checkpoint_head != current_head
    ):
        ctx.counts.clear()
        if getattr(ctx.shared, "over_limit", False):  # that place was for the landing: the retry asks for one like any other review (#835)
            ctx.why = "the head moved after its landing got a place beyond the limit; the new head waits for a place of its own"
            return "unknown"
        ctx.why = "saved gate/CI state belongs to a different PR head; restarting review on the current head"
        ctx.prev = {}
        ctx.shared.resume_status = None
        return "resume_seed_check" if _open_comment(
            ctx, state, current_head, allow_pr_move=state.get("status") == "AWAIT-HUMAN"
        ) else "new_pr"
    if state.get("status") == "BATCH-READY" and (getattr(ctx, "external_context", None) or {}).get("batch_ready_unapproved"):
        # The resume pass found no shared claim waiting at BATCH-READY for this head: the local save alone is no approval (#497).
        ctx.counts.clear()
        ctx.why = "saved BATCH-READY is not backed by a shared claim for this head; restarting review on the current head"
        ctx.prev = {}
        ctx.shared.resume_status = None
        return "new_pr"
    evidence = restored.get("gate_evidence")
    if isinstance(evidence, dict) and evidence.get("screenshot_head") not in (None, current_head):
        # An agent screenshot decision is a separate proof and cannot survive a head change.
        state.pop("screenshot_evidence_sha256", None)
        state.pop("screenshot_verdict", None)
        state.pop("screenshot_head", None)
    status = state.get("status")
    if status != "MODEL-LIMIT" and restored.get("end_status") == "MODEL-LIMIT":
        state = {**state, "status": "MODEL-LIMIT"}
        status = "MODEL-LIMIT"
    if status != "MODEL-LIMIT" and _record_value(
        getattr(ctx.shared.owner, "snapshot", None), "wake_condition"
    ) == "status:MODEL-LIMIT":
        state = {**state, "status": "MODEL-LIMIT"}
        status = "MODEL-LIMIT"
    ctx.prev = state
    ctx.shared.resume_status = status
    if status == "MODEL-LIMIT":
        stage = restored.get("node") or getattr(ctx.shared, "restored_stage", None)
        stage_context = restored.get("stage_context")
        resumable = {
            "redesign", "carry_cover", "review", "audit", "ui_review", "ui_fix", "ui_audit", "fix",
            "land_audit", "land_cover", "land_fix", "ui_final", "shared_screenshot_approval",
        }
        saved_head = restored.get("head") or state.get("head")
        if stage in resumable and saved_head == current_head and isinstance(stage_context, dict):
            ctx.info = info
            ctx.first_head = current_head
            ctx.head = saved_head
            ctx.st0 = dict(state)
            ctx.rested = state.get("rest_total") or 0
            if not _read_change_kind(ctx):
                return "unknown"
            path_fields = {"vp", "fixed_in", "summary_vp", "ui_vp", "uvp", "gp"}
            # not "ui": it was read just above, and a save from before #1255 can say "no screens" wrongly
            allowed_fields = {
                "verdict", "src", "extra", "class_note", "last_fix", "carried", "covered",
                "approved", "from_gate",
                "audited", "uv", "uhead", "ui_tag", "prev_key", "red_bad", "carry_old", "reviewer", "shot_head",
                "how", *path_fields,
            }
            pr_dir = Path(os.path.abspath(Path(ctx.pc.WORK) / "prs" / str(ctx.pr)))
            resolved_pr_dir = pr_dir.resolve()
            for name, value in stage_context.items():
                if name not in allowed_fields:
                    continue
                if name in path_fields:
                    if value is None:
                        setattr(ctx, name, None)
                        continue
                    if not isinstance(value, dict) or set(value) != {"path"} or not isinstance(value["path"], str):
                        return "new_pr"
                    path_value = Path(value["path"])
                    if path_value.is_absolute():
                        return "new_pr"
                    path = pr_dir / path_value
                    resolved_path = path.resolve()
                    try:
                        resolved_path.relative_to(resolved_pr_dir)
                    except ValueError:
                        return "new_pr"
                    if not resolved_path.exists():
                        return "new_pr"
                    setattr(ctx, name, path)
                    continue
                if value is None or type(value) in (str, bool, int, float, list, dict):
                    setattr(ctx, name, value)
            return f"model_limit_resume_{stage}"
    if status == "RECOVERY-RETRY":
        ctx.counts.clear()
    if status in restart_statuses:
        ctx.counts.clear()
        ctx.pc.set_state(ctx.pr, **state)
        saved = json.loads(st_path.read_text()) if st_path.exists() else state  # with the comments a fixer has disputed
        return "resume_seed_check" if _open_comment(ctx, saved, current_head) else "new_pr"
    waited = status == "LAND-STOPPED" or status == "WAITING-CI" and state.get("ci_wait") != "review"
    if (status == "READY" or waited and state.get("gate_at")) and ctx.external_entry != "land":
        try:
            if waited:  # it was approved once; the label may be gone since, as approval_withdrawn checks for a batch
                unapproved = ctx.pc.HUMAN_LABEL not in _label_names(info)
            else:
                unapproved = _needs_a_person(ctx, info) and not (
                    state.get("gate_at") and ctx.pc.human_signal(ctx.pr, state)[0] == "approved")
        except Exception as exc:  # noqa: BLE001 -- unreadable files or approval: nothing lands on a guess
            ctx.why = f"cannot read whether #{ctx.pr} still needs an approval: {str(exc)[:160]}"
            return "unknown"
        if unapproved:
            ctx.counts.clear()
            if _open_comment(ctx, state, current_head):
                return "resume_seed_check"
            ctx.why = f"saved {status} without the approval this pull request needs; the run starts over at this head and asks for it"
            ctx.prev = {}
            ctx.shared.resume_status = None
            return "new_pr"
    if ctx.external_entry == "land" or status == "READY":
        return "resume_land_audit"
    if status in ("LAND-STOPPED", "BATCH-READY"):
        return "resume_land_try"
    if status == "AWAIT-HUMAN":
        kind, payload = ctx.pc.human_signal(ctx.pr, state)
        if kind == "approved":
            ctx.approved = state
            return "resume_land_try"
        if kind == "feedback":
            if getattr(ctx.shared, "over_limit", False):
                ctx.why = "approval changed before an over-limit landing could continue; feedback work needs a place"
                return "unknown"
            ctx.seed = Path(ctx.pc.prepare_shared_human_seed(ctx.pr, state, payload))
            return "resume_seed_check"
        if kind in (None, "none"):
            return "no_signal"
        return "unknown"
    if status == "WAITING-CI":
        current = ctx.pc.branch_head(ctx.info or ctx.pc.pr_info(ctx.pr))
        if state.get("ci_wait") == "review":
            return "resume_stop_check" if not state.get("ci_settled") else "new_pr"
        if current != state.get("gate_head"):
            return "new_pr"
        return "resume_land_try"
    if status == "LAND-STOPPED":
        return "resume_land_try"
    return "new_pr"


def _land_stopped_state_fields(ctx):
    """Count a refused shared landing against the same per-head budget as legacy mode."""
    state = {}
    state_path = None
    try:
        state_path = ctx.pc.state_path(ctx.pr)
        if state_path.exists():
            value = json.loads(state_path.read_text())
            if isinstance(value, dict):
                state.update(value)
    except (OSError, ValueError):
        pass
    restored = getattr(ctx.shared, "restored_state", {}) or {}
    saved = restored.get("saved_state") if isinstance(restored, dict) else None
    if isinstance(saved, dict):
        state.update(saved)
    previous = getattr(ctx, "prev", None)
    if isinstance(previous, dict):
        state.update(previous)
    head = getattr(ctx, "head", None) or getattr(ctx, "first_head", None) or state.get("head")
    if not isinstance(head, str) or not head:
        return {}
    tries = dict(state.get("land_tries") or {})
    current = tries.get(head, 0)
    if type(current) is not int or current < 0:
        current = 0
    tries[head] = current + 1
    return {"head": head, "land_tries": tries}


def _retryable_state_fields(ctx):
    """Count a machine-caused shared end state against the per-head retry cap (#547)."""
    state = {}
    try:
        state_path = ctx.pc.state_path(ctx.pr)
        if state_path.exists():
            value = json.loads(state_path.read_text())
            if isinstance(value, dict):
                state.update(value)
    except (OSError, ValueError):
        pass
    restored = getattr(ctx.shared, "restored_state", {}) or {}
    saved = restored.get("saved_state") if isinstance(restored, dict) else None
    if isinstance(saved, dict):
        state.update(saved)
    previous = getattr(ctx, "prev", None)
    if isinstance(previous, dict):
        state.update(previous)
    st0 = getattr(ctx, "st0", None)
    if isinstance(st0, dict):
        state.update(st0)
    head = getattr(ctx, "head", None) or getattr(ctx, "first_head", None) or state.get("head")
    if not isinstance(head, str) or not head:
        return {}
    retries = state.get("retries")
    current = retries.get(head, 0) if isinstance(retries, dict) else 0
    if type(current) is not int or current < 0:
        current = 0
    return {"head": head, "retries": {head: current + 1}}


def _resting_state_fields(ctx):
    state = {}
    try:
        state_path = ctx.pc.state_path(ctx.pr)
        if state_path.exists():
            value = json.loads(state_path.read_text())
            if isinstance(value, dict):
                state.update(value)
    except (OSError, ValueError):
        pass
    restored = getattr(ctx.shared, "restored_state", {}) or {}
    saved = restored.get("saved_state") if isinstance(restored, dict) else None
    if isinstance(saved, dict):
        state.update(saved)
    previous = getattr(ctx, "prev", None)
    if isinstance(previous, dict):
        state.update(previous)

    head = None
    try:
        info = ctx.pc.pr_info(ctx.pr, fresh=True)
        head = ctx.pc.branch_head(info)
    except Exception as exc:  # noqa: BLE001 -- retain the best known head if the provider is unavailable
        ctx.pc.log(f"#{ctx.pr} could not refresh the head while recording RESTING state: {str(exc)[:120]}")
    if not isinstance(head, str) or not head:
        head = (
            getattr(ctx, "head", None)
            or getattr(ctx, "first_head", None)
            or state.get("head")
            or ""
        )

    rests = state.get("rests")
    rests_at_head = rests.get(head, 0) if isinstance(rests, dict) else 0
    if type(rests_at_head) is not int or rests_at_head < 0:
        rests_at_head = 0
    rest_count = rests_at_head + 1
    rest_total = state.get("rest_total", 0)
    if type(rest_total) is not int or rest_total < 0:
        rest_total = 0
    limits = getattr(ctx.pc, "LIM", {})
    max_hours = limits.get("rest_hours_max", 8) if isinstance(limits, dict) else 8
    if not isinstance(max_hours, (int, float)) or max_hours < 1:
        max_hours = 8
    fields = {
        "head": head,
        "rests": {head: rest_count},
        "rest_until": time.time() + 3600 * min(max_hours, 2 ** (rest_count - 1)),
        "rest_total": rest_total + 1,
    }
    for name in ("redesigns", "stuck_lifts", "stuck_head"):
        if name in state:
            fields[name] = state[name]
    return fields


def finish(ctx, status, end):
    """Persist shared lifecycle only while the final generation is still current."""
    if status == "MODEL-LIMIT":
        ctx.end_status = status
    owner = ctx.shared.owner
    if ctx.why:
        ctx.pc.log(f"{status}: {ctx.why}")
    if owner is None:
        return status
    if ctx.pc.DRY:
        _deactivate(ctx)
        return status
    place_transition_attempted = False
    place_transition_confirmed = False
    place_transition_event = None
    place_transition_reason = None
    why = ctx.why
    if not why and owner.kind == "pr":
        state_path = getattr(ctx.pc, "state_path", None)
        if callable(state_path):
            try:
                saved_state = json.loads(
                    state_path(owner.number).read_text(encoding="utf-8")
                )
            except (OSError, TypeError, ValueError):
                saved_state = {}
            if (
                isinstance(saved_state, dict)
                and saved_state.get("status") == status
                and isinstance(saved_state.get("why"), str)
            ):
                why = saved_state["why"]
    why = why or end.get("means") or status
    try:
        if not owner.authority.verify(owner.resource, owner.generation, owner.run_id):
            latest = owner.authority.read(owner.resource)
            if (
                status == "NEEDS-PERSON"
                and latest is not None
                and latest.record.generation == owner.generation
                and latest.record.run_id == owner.run_id
                and _claim_lifecycle(latest) == "waiting"
                and latest.record.wake_condition == "status:NEEDS-PERSON"
            ):
                try:
                    ctx.pc.ledger(
                        pr=owner.number,
                        stage="shared-end",
                        status=status,
                        generation=owner.generation,
                        why=why,
                    )
                except Exception:  # noqa: BLE001, S110 -- the generation-bearing local end remains available
                    pass
                _deactivate(ctx)
                _note_place(ctx, owner, place_log.PARKED_FREE, place_log.ended(status, why))
                return status
            ctx.pc.log(
                f"#{owner.number} shared owner changed before finalization; leaving remote state untouched"
            )
            _deactivate(ctx)
            return "CLAIMED"
        retryable = owner.kind == "pr" and status in getattr(ctx.pc, "RETRYABLE", ())
        state_fields = {}
        if owner.kind == "pr":
            state_fields = (
                _land_stopped_state_fields(ctx)
                if status == "LAND-STOPPED"
                else _resting_state_fields(ctx)
                if status == "RESTING"
                else _retryable_state_fields(ctx)
                if retryable
                else {}
            )
            if status == "NEEDS-PERSON" and _missing_capability_reason(why):
                state_fields["needs_person_config_version"] = (
                    _needs_person_configuration_version(ctx)
                )
        retry_cap = getattr(ctx.pc, "RETRY_CAP", None)
        tried = max((state_fields.get("retries") or {}).values(), default=0) if retryable else 0
        retry_cap_hit = retryable and type(retry_cap) is int and retry_cap > 0 and tried >= retry_cap
        progress_stage = "needs_person" if retry_cap_hit else {
            "AWAIT-HUMAN": "human_gate",
            "WAITING-CI": "ci",
            "WAITING-PR": "resting",
            "BUILD-ERROR": "resting",
            "NEEDS-PERSON": "needs_person",
            "POLICY-HOLD": "needs_person",
            "STUCK": "needs_person",
            "READY": "ready",
            "BATCH-READY": "batch_ready",
            "RESTING": "resting",
            "CI-HEAD-MOVED": "ci",
            "LAND-STOPPED": "land",
        }.get(status, "complete")
        vis_ok = _visibility(
            ctx,
            owner,
            f"complete:{owner.generation}:{status}",
            stage=progress_stage,
            message=f"shared run ended with {status}: {why}",
        )
        if retryable:
            needs_label = getattr(ctx.pc, "NEEDS_PERSON_LABEL", "chain/needs-person")
            state_fields["chain_label"] = needs_label if (retry_cap_hit and vis_ok) else ""
        # Existing local state and ledger remain useful on this host. The shared claim itself is the durable lifecycle
        # record; a publisher projection is a separate operation and must not be guessed on ambiguous responses.
        if owner.kind == "pr":
            try:
                ctx.pc.set_state(
                    owner.number,
                    status=status,
                    why=why,
                    shared_generation=owner.generation,
                    **state_fields,
                )
            except Exception as exc:  # a saved global model pause still ends this run safely
                if status != "MODEL-LIMIT":
                    raise
                ctx.pc.log(
                    f"#{owner.number} could not save its local MODEL-LIMIT status ({type(exc).__name__}); "
                    "keeping the shared run parked"
                )
        elif owner.kind == "issue":
            ctx.pc.issue_set(
                owner.number, status=status, why=why, shared_generation=owner.generation
            )
        complete_batch_fix = (getattr(ctx, "external_context", None) or {}).get("batch_fix_complete")
        if status not in ("CLAIMED", "RECOVERY-RETRY") and callable(complete_batch_fix):
            complete_batch_fix()
        parked = end.get("group") in ("waiting", "parked")
        if parked and owner.kind == "pr":
            # A live worker checkpoint uses its exact stage worktree. Normal CLI
            # workers have exited by this point, so capture a clean detached
            # worktree at the freshly verified PR head and carry forward any safe
            # same-head checkpoint state.
            if _worker_is_active(ctx, owner):
                result = (
                    owner.supervisor.checkpoint_now()
                    if owner.supervisor is not None
                    else None
                )
            else:
                result = _final_parked_checkpoint(ctx, owner)
            if getattr(result, "status", None) != "confirmed":
                detail = getattr(result, "detail", None)
                if owner.supervisor is not None:
                    owner.supervisor.release()
                # The run ends here, so its claim would hold a place until the takeover, for nothing (#763). After a machine
                # failure it stays: that wait is the only pause between the retries.
                failed = status in {
                    "CI-TIMEOUT",
                    "ERROR",
                    "FETCH-FAILED",
                    "RECOVERY-RETRY",
                    "STACK-DOWN",
                }  # a saved workflow may not mark RECOVERY-RETRY retryable (#748)
                latest = None if failed else owner.authority.read(owner.resource)
                over = latest is not None and not latest.record.pending_effect and not _worker_is_active(ctx, owner)
                ctx.pc.log(
                    f"#{owner.number} could not confirm the final parked checkpoint; "
                    + ("the run gives the claim back" if over else "leaving the claim recoverable")
                    + (f": {str(detail)[:160]}" if detail else "")
                )
                if over:
                    place_transition_attempted = True
                    place_transition_event = place_log.GAVE_BACK
                    place_transition_reason = "the run ended but its saved progress could not be confirmed"
                    owner.authority.release(owner.resource, owner.generation, owner.run_id, stage=ctx.node)
                    place_transition_confirmed = True
                elif not failed and latest is None:
                    place_transition_event = place_log.UNCONFIRMED
                    place_transition_reason = "the claim could not be read after the final checkpoint failed"
                else:
                    place_transition_event = place_log.STILL_HELD
                    place_transition_reason = "the run ended but its saved progress could not be confirmed"
                _deactivate(ctx)
                _note_place(ctx, owner, place_transition_event, place_transition_reason)
                return status if status == "MODEL-LIMIT" else "RECOVERY-RETRY"
            # Stop heartbeats/checkpoints before establishing the final
            # provider-update watermark. A checkpoint projection can itself
            # comment on the PR and advance updatedAt.
            if owner.supervisor is not None:
                owner.supervisor.release()
                if status == "LAND-STOPPED":
                    supervisor_thread = getattr(owner.supervisor, "_thread", None)
                    if supervisor_thread is not None and supervisor_thread.is_alive():
                        raise SharedStepError(
                            "shared projection supervisor did not stop before parking"
                        )
            latest = owner.authority.read(owner.resource)
            if (
                latest is None
                or latest.record.generation != owner.generation
                or latest.record.run_id != owner.run_id
                or latest.record.checkpoint_oid != result.checkpoint_oid
            ):
                raise SharedStepError(
                    "final parked checkpoint changed before the claim could be parked"
                )
            owner.snapshot = latest
        # No further worker progress is expected once lifecycle completion starts.
        if owner.supervisor is not None:
            owner.supervisor.release()
        if owner.kind == "repository":
            stage = (
                f"scout:{int(time.time() * 1000)}"
                if getattr(ctx.shared, "scout_result", None)
                else "scout:skipped"
            )
            owner.authority.release(
                owner.resource, owner.generation, owner.run_id, stage=stage
            )
        elif parked:
            park_options = {}
            if status == "NEEDS-PERSON":
                park_options["wake_updated_at_utc_ms"] = int(time.time() * 1000)
            if owner.kind == "pr" and status == "LAND-STOPPED":
                wake_updated_at_utc_ms = None
                # The final checkpoint projection can post a GitHub comment.
                # Read its resulting updatedAt only after the projection
                # supervisor has stopped, then persist that watermark on the
                # WAITING claim itself.
                try:
                    info = ctx.pc.pr_info(owner.number, fresh=True)
                    updated_at = _provider_timestamp(
                        info.get("updatedAt") if isinstance(info, dict) else None
                    )
                    if updated_at is not None and updated_at > 0:
                        wake_updated_at_utc_ms = int(updated_at * 1000)
                except (Exception, Limited) as exc:  # noqa: BLE001 -- provider metadata failures leave the wake unconfirmed
                    if isinstance(exc, Limited):
                        ctx.limited = exc  # the engine stops the run LIMITED after finish (#513)
                    updated_at = None
                if wake_updated_at_utc_ms is None:
                    ctx.pc.log(
                        f"#{owner.number} cannot confirm the final LAND-STOPPED provider update watermark; leaving the claim recoverable"
                    )
                    _deactivate(ctx)
                    _note_place(ctx, owner, place_log.STILL_HELD,
                                "the run ended but GitHub did not confirm the pull request's last update")
                    return "RECOVERY-RETRY"
                park_options["wake_updated_at_utc_ms"] = wake_updated_at_utc_ms
            place_transition_event = (
                place_log.PARKED_KEEPS if status == "WAITING-CI" else place_log.PARKED_FREE
            )
            place_transition_reason = place_log.ended(status, why)
            place_transition_attempted = True
            owner.authority.park(
                owner.resource,
                owner.generation,
                owner.run_id,
                reason=why,
                wake_condition=(f"preflight-pr:{ctx.shared.preflight_wait_pr}"
                                if status == "WAITING-PR" else
                                f"build-error-until:{ctx.shared.build_error_retry_at}"
                                if status == "BUILD-ERROR" else f"status:{status}"),
                stage=ctx.node,
                **park_options,
            )
            place_transition_confirmed = True
        else:
            place_transition_event = place_log.GAVE_BACK
            place_transition_reason = place_log.ended(status, why)
            place_transition_attempted = True
            owner.authority.release(
                owner.resource, owner.generation, owner.run_id, stage=ctx.node
            )
            place_transition_confirmed = True
        try:
            if owner.kind != "repository":
                ctx.pc.ledger(
                    **(
                        {"pr": owner.number}
                        if owner.kind == "pr"
                        else {"issue": owner.number}
                    ),
                    stage="shared-end",
                    status=status,
                    generation=owner.generation,
                    why=why,
                )
        except Exception:  # noqa: BLE001, S110 -- ledger receipts must not block authority finalization
            pass
        _deactivate(ctx)
        _note_place(ctx, owner, place_transition_event, place_transition_reason)
        return status
    except (Exception, Limited) as exc:  # noqa: BLE001 -- finalization spans remote publication and authority transports
        if isinstance(exc, Limited):
            ctx.limited = exc  # a BaseException; the engine stops the run LIMITED after finish (#513)
        ctx.pc.log(
            f"shared finalization failed for {owner.kind} #{owner.number}: {str(exc)[:160]}"
        )
        if place_transition_confirmed:
            event = place_transition_event
            reason = place_transition_reason
        elif place_transition_event == place_log.UNCONFIRMED:
            event = place_log.UNCONFIRMED
            reason = place_transition_reason
        elif place_transition_attempted:
            if isinstance(exc, (OSError, RefStoreError)):
                event = place_log.UNCONFIRMED
                reason = f"the place transition outcome could not be confirmed: {str(exc)[:160]}"
            else:
                event = place_log.STILL_HELD
                reason = (
                    f"the run could not be closed: {str(exc)[:160]} "
                    f"(it was ending because: {place_log.ended(status, why)})"
                )
        else:
            event = place_transition_event or place_log.STILL_HELD
            reason = place_transition_reason or (
                f"the run could not be closed: {str(exc)[:160]} "
                f"(it was ending because: {place_log.ended(status, why)})"
            )
        _note_place(ctx, owner, event, reason)
        _deactivate(ctx)
        try:
            if owner.authority.verify(owner.resource, owner.generation, owner.run_id):
                owner.authority.observe_staleness(owner.resource)
        except (Exception, Limited) as observation_exc:  # noqa: BLE001 -- recovery still reports the finalization failure
            ctx.pc.log(
                f"#{owner.number} could not start a stale ownership observation: {str(observation_exc)[:160]}"
            )
        return status if status == "MODEL-LIMIT" else "RECOVERY-RETRY"


def _note_place(ctx, owner, event, reason):
    if owner.kind != "repository":  # the repository-wide scout claim takes no place
        place_log.note(ctx.pc, owner.kind, owner.number, event, reason)


def before_node(ctx, node):
    """Verify the owner and publish the configured stage when this node starts."""
    owner = ctx.shared.owner
    if owner is None or ctx.pc.DRY:
        return True
    github = ctx.shared.config.get("github", {})
    stage = node.get("settings", {}).get("state_label")
    if not stage:
        stage = github.get("stage_aliases", {}).get(ctx.node, ctx.node)
    if stage not in github.get("stage_labels", {}):
        stage = None
    if not stage and node.get("do", "").startswith("shared_"):
        return True
    try:
        if owner.supervisor is not None:
            owner.supervisor.assert_owned()
        if not owner.authority.verify(owner.resource, owner.generation, owner.run_id):
            raise SharedStepError("shared generation is no longer current")
        if stage:
            counts = ",".join(
                f"{key}={value}" for key, value in sorted(ctx.counts.items())
            )
            head = (
                getattr(ctx, "head", None)
                or getattr(ctx, "first_head", None)
                or "unknown"
            )
            event_id = f"stage:{ctx.node}:{stage}:{counts}:{head}"
            _visibility(
                ctx,
                owner,
                event_id,
                stage=stage,
                message=f"starting {stage} at {str(head)[:12]}",
            )
        return True
    except Exception as exc:  # noqa: BLE001 -- visibility verification includes authority and GitHub transports
        ctx.why = f"shared owner or stage visibility check failed before {ctx.node}: {str(exc)[:160]}"
        return False


STEPS = {
    "shared_select": shared_select,
    "shared_pick_issue": shared_pick_issue,
    "shared_claim": shared_claim,
    "shared_issue_verify": shared_issue_verify,
    "shared_pr_verify": shared_pr_verify,
    "shared_restore": shared_restore,
    "shared_pr_restore": shared_pr_restore,
    "shared_reconcile": shared_reconcile,
    "shared_pr_reconcile": shared_pr_reconcile,
    "shared_build": shared_build,
    "shared_handoff": shared_handoff,
    "shared_join_active_pr": shared_join_active_pr,
    "shared_handoff_verify": shared_handoff_verify,
    "shared_handoff_restore": shared_handoff_restore,
    "shared_release_issue": shared_release_issue,
    "shared_recover": shared_recover,
    "shared_scout": shared_scout,
    "shared_screenshot_approval": shared_screenshot_approval,
    "shared_candidate_reconcile": shared_candidate_reconcile,
    "shared_resume_dispatch": shared_resume_dispatch,
}
