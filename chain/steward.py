"""Bounded, model-free maintenance jobs for repository issues and pull requests."""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

import github

_TYPE_JOB = "type_labels"
_PENDING_JOBS = ("unreproduced", "stuck")
_TERMINAL_CLAIMS = {"complete", "released"}


class _RateLimited(RuntimeError):
    """A GitHub request was refused by the shared rate-limit guard."""


def _write_options(args, allowed, required=()):
    """Accept only the option/value pairs needed by an allowlisted write."""
    flags = []
    index = 0
    while index < len(args):
        value = str(args[index])
        if value.startswith("--"):
            flag, separator, inline_value = value.partition("=")
            if separator:
                if flag not in allowed or not inline_value:
                    return False
                flags.append(flag)
                index += 1
                continue
            if value not in allowed or index + 1 >= len(args):
                return False
            next_value = str(args[index + 1])
            if next_value.startswith("--"):
                return False
            flags.append(value)
            index += 2
        else:
            index += 1
    return len(flags) == len(set(flags)) and set(required) <= set(flags)


def _has_number(args):
    return len(args) > 2 and str(args[2]).isdigit() and int(args[2]) > 0


def _allowed_gh(verb, args):
    if len(args) < 2 or str(args[1]) != verb:
        return False
    command = (str(args[0]), verb)
    if command in {
        ("label", "list"),
        ("issue", "list"),
        ("issue", "view"),
        ("pr", "list"),
        ("pr", "view"),
    }:
        return True
    if command in {("issue", "edit"), ("pr", "edit")}:
        return _has_number(args) and _write_options(
            args[3:], {"--add-label", "--repo"}, {"--add-label", "--repo"}
        )
    if command in {("issue", "comment"), ("pr", "comment")}:
        return _has_number(args) and _write_options(
            args[3:], {"--body", "--repo"}, {"--body", "--repo"}
        )
    if command == ("issue", "close"):
        return _has_number(args) and _write_options(args[3:], {"--repo"}, {"--repo"})
    if command == ("issue", "create"):
        return (
            "--title" in args
            and "--body" in args
            and _write_options(
                args[2:], {"--title", "--body", "--label", "--repo"}, {"--title", "--body", "--repo"}
            )
        )
    return False


def run_gh(verb, args, *, runner=None, rate_guard=True):
    """Run one allowlisted `gh` operation, using a list so arguments are never shell-expanded."""
    command = list(map(str, args))
    if not _allowed_gh(str(verb), command):
        raise ValueError(f"refused GitHub verb: {verb}")
    try:
        if runner is None:
            result = github.run(command, check=True, rate_guard=rate_guard)
        else:
            result = runner(command, check=True)
    except github.Limited as exc:
        raise _RateLimited(str(exc)) from exc
    if getattr(result, "returncode", 0) == github.EX_LIMITED:
        raise _RateLimited(getattr(result, "stderr", "") or "GitHub rate limit pause")
    if getattr(result, "returncode", 0):
        detail = getattr(result, "stderr", "") or getattr(result, "stdout", "")
        raise RuntimeError(f"GitHub {verb} failed: {github.scrub(str(detail))[-300:]}")
    return result


def _json_result(result, description):
    if isinstance(result, (dict, list)):
        return result
    raw = getattr(result, "stdout", result)
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"GitHub returned invalid JSON for {description}") from exc


def _label_names(rows):
    if not isinstance(rows, list):
        raise RuntimeError("GitHub returned an invalid label list")
    names = set()
    for row in rows:
        if not isinstance(row, dict):
            raise RuntimeError("GitHub returned an invalid label list")
        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise RuntimeError("GitHub returned an invalid label list")
        names.add(name.casefold())
    return names


def _item_labels(item):
    if not isinstance(item, dict):
        return None
    labels = item.get("labels")
    if not isinstance(labels, list):
        return None
    names = set()
    for label in labels:
        if not isinstance(label, dict):
            return None
        name = label.get("name")
        if not isinstance(name, str) or not name:
            return None
        names.add(name.casefold())
    return names


def _author(item) -> str | None:
    author = item.get("author") if isinstance(item, dict) else None
    if not isinstance(author, dict):
        return None
    login = author.get("login")
    return login if isinstance(login, str) and login else None


def _steward_comment_marker(kind, number):
    return f"<!-- pr-chain-steward:{_TYPE_JOB}:{kind}:{number} -->"


def _steward_comment_author():
    import config as chain_config

    manifest = getattr(chain_config, "SHARED_CONFIG", None)
    github_settings = manifest.get("github", {}) if isinstance(manifest, dict) else {}
    app_slug = github_settings.get("publisher_app_slug") if isinstance(github_settings, dict) else None
    if isinstance(app_slug, str) and app_slug.strip():
        return f"{app_slug.strip()}[bot]"
    return github.login_for()


def _has_steward_comment(item, body):
    comments = item.get("comments")
    if not isinstance(comments, list):
        raise RuntimeError("GitHub returned an invalid comment list")
    publisher = None
    for comment in comments:
        if not isinstance(comment, dict):
            raise RuntimeError("GitHub returned an invalid comment list")
        comment_body = comment.get("body")
        author = comment.get("author")
        if (
            not isinstance(comment_body, str)
            or not isinstance(author, dict)
            or not isinstance(author.get("login"), str)
        ):
            raise RuntimeError("GitHub returned an invalid comment list")
        if comment_body.strip() != body:
            continue
        if publisher is None:
            publisher = _steward_comment_author().casefold()
        if author["login"].casefold() == publisher:
            return True
    return False


def _prefix_for(title, mapping):
    title = str(title or "").strip()
    for prefix in sorted(mapping, key=lambda value: (-len(value), value.casefold())):
        pattern = rf"^{re.escape(prefix)}(?:\([^()\r\n]*\))?!?:"
        if re.match(pattern, title, re.IGNORECASE | re.ASCII):
            return prefix, mapping[prefix]
    return None, None


def _live_shared_claims(cfg, *, temporary=False):
    """Read shared claim records once; a transport error fails closed in the caller."""
    import config as chain_config
    from shared_authority import CLAIM_REF_PREFIX, SharedAuthority

    manifest = getattr(chain_config, "SHARED_CONFIG", None)
    if manifest is None:
        raise RuntimeError("shared claim configuration is unavailable")
    authority = SharedAuthority.from_config(manifest, cfg.checkout)
    if temporary:
        remote = authority.store.remote
        remote_result = subprocess.run(
            ["git", "-C", str(cfg.checkout), "remote", "get-url", remote],
            capture_output=True,
            text=True,
            check=False,
        )
        remote_url = remote_result.stdout.strip() if remote_result.returncode == 0 else ""
        remote_url = remote_url or remote
        temporary_remote = "pr-chain-steward"
        with tempfile.TemporaryDirectory(prefix="pr-chain-steward-claims-") as scratch:
            scratch_repo = Path(scratch) / "claims.git"
            subprocess.run(
                ["git", "init", "--bare", "--quiet", str(scratch_repo)],
                capture_output=True,
                text=True,
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(scratch_repo), "remote", "add", temporary_remote, remote_url],
                capture_output=True,
                text=True,
                check=True,
            )
            temporary_authority = SharedAuthority.from_config(manifest, scratch_repo, remote=temporary_remote)
            records = temporary_authority.store.read_records(f"{CLAIM_REF_PREFIX}/*")
    else:
        records = authority.store.read_records(f"{CLAIM_REF_PREFIX}/*")
    repository = str(cfg.slug).casefold()
    return {
        (record.resource.kind.value, record.resource.number)
        for record in records.values()
        if record.resource.repository.casefold() == repository
        and record.resource.number is not None
        and record.lifecycle.value not in _TERMINAL_CLAIMS
    }


@contextmanager
def _shared_item_claim(cfg, kind, number):
    import config as chain_config
    from shared_checkpoint import WorkerSupervisor
    from shared_authority import (
        ClaimConflict,
        ClaimLifecycle,
        ResourceIdentity,
        ResourceKind,
        SharedAuthority,
    )

    manifest = getattr(chain_config, "SHARED_CONFIG", None)
    if manifest is None:
        raise RuntimeError("shared claim configuration is unavailable")
    authority_config = dict(manifest)
    shared_key = "shared_authority" if "shared_authority" in authority_config else "shared"
    shared_settings = dict(authority_config.get(shared_key, {}))
    shared_settings["max_observation_gap_seconds"] = max(
        float(shared_settings.get("max_observation_gap_seconds", 0)),
        cfg.steward["interval_hours"] * 3600 + 3600,
    )
    authority_config[shared_key] = shared_settings
    authority = SharedAuthority.from_config(authority_config, cfg.checkout)
    resource = ResourceIdentity(str(cfg.slug), ResourceKind(kind), number)
    current = authority.read(resource)
    run_id = f"steward-{uuid.uuid4().hex}"
    try:
        if current is not None and current.record.lifecycle != ClaimLifecycle.RELEASED:
            if current.record.environment_id != "steward" or not current.record.run_id.startswith("steward-"):
                yield False
                return
            observation = authority.observe_staleness(resource)
            if observation is None or time.monotonic() < observation.ready_at_monotonic:
                yield False
                return
            snapshot = authority.takeover(resource, observation, "steward", run_id)
        else:
            snapshot = authority.acquire(
                resource,
                "steward",
                run_id,
                expected_oid=current.oid if current else None,
                allow_released=current is not None,
                operation_id=f"{run_id}:acquire",
            )
    except ClaimConflict:
        yield False
        return

    heartbeat_interval = authority.heartbeat_interval_seconds / 3
    supervisor = WorkerSupervisor(
        heartbeat=lambda: authority.heartbeat(
            resource,
            snapshot.record.generation,
            run_id,
            stage="steward",
        ),
        heartbeat_interval=heartbeat_interval,
        checkpoint_interval=heartbeat_interval,
        poll_interval=heartbeat_interval / 3,
        worker_alive=lambda: True,
    ).start()
    try:
        yield supervisor
    finally:
        supervisor.stop(timeout=None)
        authority.release(
            resource,
            snapshot.record.generation,
            run_id,
            stage="steward",
            operation_id=f"{run_id}:release",
        )


@contextmanager
def _pass_lock(work):
    path = Path(work)
    path.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _record(ledger, row):
    if ledger is not None:
        ledger(**row)


def _ledger_row(kind, number, status, *, prefix=None, label=None, title=""):
    row = {
        "stage": "steward",
        "role": "steward",
        "job": _TYPE_JOB,
        "pr": number if kind == "pr" else f"i{number}",
        "item": f"{kind}#{number}",
        "status": status,
    }
    if kind == "issue":
        row["issue"] = number
    if prefix:
        row["prefix"] = prefix
    if label:
        row["label"] = label
    if title:
        row["title"] = str(title)[:160]
    return row


def _mode(cfg):
    jobs = cfg.steward["jobs"]
    return jobs.get(_TYPE_JOB, "report")


def _new_result(cfg):
    return {
        "status": "complete",
        "items": [],
        "writes": 0,
        "model_calls": 0,
        "pending_jobs": {
            name: cfg.steward["jobs"].get(name, "report")
            for name in _PENDING_JOBS
            if cfg.steward["jobs"].get(name, "report") != "off"
        },
    }


def _run_pass(cfg, *, ledger, dry_run, runner, claim_reader, local_claim_reader, exclusion_reader, result):
    mode = _mode(cfg)
    if mode == "off":
        result["status"] = "off"
        if not dry_run:
            _record(ledger, {"stage": "steward", "role": "steward", "job": _TYPE_JOB, "status": "off"})
        return result

    slug = str(getattr(cfg, "slug", "")).strip()
    if not slug:
        raise RuntimeError("steward needs [repo].slug to be configured")
    settings = cfg.steward
    label_map = settings["labels"]["types"]
    type_labels = {str(label).casefold() for label in label_map.values()}
    hold_label = str(settings["labels"]["hold"]).casefold()
    blocked_labels = {str(label).casefold() for label in getattr(cfg, "block_labels", ())}
    authors = {str(author).casefold() for author in getattr(cfg, "authors", ())}
    repo_arg = ["--repo", slug]
    def gh(verb, args):
        return run_gh(verb, args, runner=runner, rate_guard=not dry_run)

    available_labels = _label_names(_json_result(
        gh("list", ["label", "list", *repo_arg, "--limit", "1000", "--json", "name"]),
        "repository labels",
    ))
    candidates = []
    for kind in ("issue", "pr"):
        fields = "number,title,labels,author" + (",headRefName" if kind == "pr" else "")
        raw = _json_result(
            gh("list", [kind, "list", *repo_arg, "--state", "open", "--limit", "1000",
                         "--json", fields]),
            f"open {kind}s",
        )
        if not isinstance(raw, list):
            raise RuntimeError(f"GitHub returned an invalid open {kind} list")
        candidates.extend((kind, item) for item in raw if isinstance(item, dict))

    use_shared_claims = claim_reader is None
    if use_shared_claims:
        shared_claims = _live_shared_claims(cfg, temporary=(dry_run or mode != "act"))

        def claim_reader(kind, number):
            return (kind, number) in shared_claims

    use_claim_snapshot = not (mode == "act" and not dry_run and use_shared_claims)

    for kind, listed in candidates:
        number = listed.get("number")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            continue
        listed_prefix, listed_label = _prefix_for(listed.get("title"), label_map)
        if listed_prefix is None:
            continue
        item = {"item": f"{kind}#{number}", "prefix": listed_prefix, "label": listed_label}
        result["items"].append(item)
        status = None

        labels = _item_labels(listed)
        if labels is None:
            status = "skip_invalid_labels"
        elif exclusion_reader is not None and exclusion_reader(kind, listed):
            status = "skip_excluded"
        elif labels & type_labels:
            status = "skip_type_label"
        elif hold_label in labels:
            status = "skip_hold_label"
        elif labels & blocked_labels:
            status = "skip_blocked_label"
        elif (author := _author(listed)) is None or author.casefold() not in authors:
            status = "skip_author"
        elif local_claim_reader is not None and local_claim_reader(kind, number):
            status = "skip_local_claim"
        elif use_claim_snapshot and claim_reader(kind, number):
            status = "skip_shared_claim"
        elif str(listed_label).casefold() not in available_labels:
            status = "skip_missing_label"

        current = listed
        with ExitStack() as stack:
            act_claim = True
            claim_guard = nullcontext(True)
            if status is None and mode == "act" and not dry_run and use_shared_claims:
                claim_guard = _shared_item_claim(cfg, kind, number)
            if status is None and mode == "act" and not dry_run:
                act_claim = stack.enter_context(claim_guard)
                if not act_claim:
                    status = "skip_shared_claim"

            if status is None and mode == "act" and not dry_run:
                fields = "number,state,title,labels,author,comments" + (",headRefName" if kind == "pr" else "")
                current = _json_result(
                    gh("view", [kind, "view", str(number), *repo_arg, "--json", fields]),
                    f"{kind} #{number}",
                )
                if not isinstance(current, dict) or current.get("number") != number:
                    raise RuntimeError(f"GitHub returned an invalid {kind} #{number} view")
                if str(current.get("state", "")).upper() != "OPEN":
                    status = "skip_not_open"
                else:
                    prefix, label = _prefix_for(current.get("title"), label_map)
                    if prefix is None:
                        status = "skip_title_changed"
                    else:
                        item.update(prefix=prefix, label=label)
                        labels = _item_labels(current)
                        if labels is None:
                            status = "skip_invalid_labels"
                        elif exclusion_reader is not None and exclusion_reader(kind, current):
                            status = "skip_excluded"
                        elif labels & type_labels:
                            status = "skip_type_label"
                        elif hold_label in labels:
                            status = "skip_hold_label"
                        elif labels & blocked_labels:
                            status = "skip_blocked_label"
                        elif (author := _author(current)) is None or author.casefold() not in authors:
                            status = "skip_author"
                        elif local_claim_reader is not None and local_claim_reader(kind, number):
                            status = "skip_local_claim"
                        elif use_claim_snapshot and claim_reader(kind, number):
                            status = "skip_shared_claim"
                        elif str(label).casefold() not in available_labels:
                            status = "skip_missing_label"

            if status is None:
                if dry_run:
                    status = "would_label"
                elif mode == "report":
                    status = "report"
                else:
                    prefix, label = item["prefix"], item["label"]
                    remaining = settings["max_writes_per_pass"] - result["writes"]
                    if remaining < 1:
                        status = "skip_write_cap"
                    else:
                        marker = _steward_comment_marker(kind, number)
                        comment_body = f"Steward identified `{label}` from the `{prefix}:` title prefix. {marker}"
                        has_comment = _has_steward_comment(current, comment_body)
                        writes_needed = 1 if has_comment else 2
                        if remaining < writes_needed:
                            status = "skip_write_cap"
                        else:
                            writes_before = result["writes"]
                            try:
                                if act_claim is not True:
                                    act_claim.assert_owned()
                                if not has_comment:
                                    gh("comment", [kind, "comment", str(number), "--body",
                                                   comment_body, *repo_arg])
                                    result["writes"] += 1
                                if act_claim is not True:
                                    act_claim.assert_owned()
                                label_arg = str(label)
                                if label_arg.startswith("-"):
                                    edit_args = [kind, "edit", str(number), f"--add-label={label_arg}", *repo_arg]
                                else:
                                    edit_args = [kind, "edit", str(number), "--add-label", label_arg, *repo_arg]
                                gh("edit", edit_args)
                                result["writes"] += 1
                                status = "labeled"
                            except Exception:
                                if result["writes"] > writes_before:
                                    _record(ledger, _ledger_row(kind, number, "partial_write", prefix=prefix,
                                                                label=label, title=current.get("title", "")))
                                raise

        item["status"] = status
        if not dry_run:
            _record(ledger, _ledger_row(kind, number, status, prefix=item["prefix"],
                                        label=item["label"], title=current.get("title", "")))

    if not result["items"] and not dry_run:
        _record(ledger, {"stage": "steward", "role": "steward", "job": _TYPE_JOB,
                         "status": "no_candidates"})
    return result


def run(cfg, work, *, ledger=None, dry_run=False, runner=None, claim_reader=None,
        local_claim_reader=None, exclusion_reader=None):
    """Run the configured type-label job once, with one cross-process write budget."""
    result = _new_result(cfg)
    if dry_run:
        try:
            return _run_pass(cfg, ledger=ledger, dry_run=dry_run, runner=runner,
                             claim_reader=claim_reader, local_claim_reader=local_claim_reader,
                             exclusion_reader=exclusion_reader, result=result)
        except _RateLimited:
            result["status"] = "rate_limited"
            return result

    with _pass_lock(work):
        try:
            return _run_pass(cfg, ledger=ledger, dry_run=False, runner=runner,
                             claim_reader=claim_reader, local_claim_reader=local_claim_reader,
                             exclusion_reader=exclusion_reader, result=result)
        except _RateLimited:
            result["status"] = "rate_limited"
            _record(ledger, {"stage": "steward", "role": "steward", "job": _TYPE_JOB,
                             "status": "rate_limited"})
            return result


def can_schedule(*, interval_elapsed, slot_free, chain_waiting, rate_paused, pass_running=False):
    """Return true only when the interval is due and no steward pass is already running."""
    return bool(interval_elapsed and slot_free and not chain_waiting and not rate_paused and not pass_running)


def is_due(work, interval_hours, *, now=None):
    """Check the newest valid steward ledger timestamp, tolerating a missing or torn ledger."""
    current = datetime.now(UTC).timestamp() if now is None else float(now)
    ledger_path = Path(work) / "ledger.jsonl"
    try:
        lines = ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    latest = None
    for line in lines:
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("stage") != "steward" or not row.get("ts"):
                continue
            stamp = datetime.fromisoformat(str(row["ts"]))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=UTC)
            epoch = stamp.timestamp()
        except (ValueError, TypeError, OverflowError):
            continue
        latest = epoch if latest is None else max(latest, epoch)
    return latest is None or current - latest >= float(interval_hours) * 3600
