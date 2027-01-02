"""Execute an authenticated write only after recording intent on the owned resource."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import github
from shared_authority import PendingEffect as AuthorityPendingEffect

log = logging.getLogger(__name__)


class PendingEffect(RuntimeError):
    """This operation requires authoritative reconciliation before another write."""


@dataclass(frozen=True)
class Confirmed:
    """A read of the provider established the outcome of the intended operation."""

    value: Any


Unknown = object()
TIMELINE_RETRY_AFTER_MS = 24 * 60 * 60 * 1000
Absent = object()  # a complete read of the provider found no trace of the write; Unknown says nothing about it


class Publisher:
    def __init__(self, authority, snapshot):
        self.authority = authority
        self.snapshot = snapshot

    def perform(self, operation_id, kind, details, send, reconcile=None):
        """Only the process winning the new intent may send this write.

        Reconciliation is read-only. A missing object cannot establish that an
        in-flight request will never reach the provider.
        """
        serialize = getattr(self.authority, "serialize_operation", None)
        lock = serialize(self.snapshot) if callable(serialize) else nullcontext()
        with lock:
            return self._perform_locked(operation_id, kind, details, send, reconcile)

    def _perform_locked(self, operation_id, kind, details, send, reconcile):
        try:
            status = self.authority.begin_effect(self.snapshot, operation_id, kind, details)
        except AuthorityPendingEffect as exc:
            if kind != "github-timeline":
                raise
            raise PendingEffect(str(exc)) from exc
        if status.completed:
            return status.result
        if status.started:
            try:
                value = send()
            except github.Limited:
                if kind == "stage-comment":  # one request, and a refused request was not carried out (#729)
                    self.authority.drop_effect(self.snapshot, operation_id)
                elif details.get("action") == "run-cancel":  # nothing waits for it, so it is settled as refused (#1021)
                    self.authority.finish_effect(self.snapshot, operation_id, {"returncode": 75, "stdout": ""})
                raise
            except Exception as exc:
                # Only our own messages: another exception can carry the command and its body (#1187).
                message = (str(exc) if kind == "github-land" and isinstance(exc, PendingEffect)
                           else type(exc).__name__)
                log.warning("%s write failed: %s", kind, message)
                if reconcile is None:
                    raise PendingEffect(f"{kind} has an unconfirmed outcome") from exc
            else:
                self.authority.finish_effect(self.snapshot, operation_id, value)
                return value
        if reconcile is not None:
            try:
                outcome = reconcile(details)
            except (Exception, github.Limited) as exc:
                if details.get("action") == "run-cancel":
                    self.authority.drop_effect(self.snapshot, operation_id)
                    raise PendingEffect(f"{kind} has an unconfirmed outcome") from exc
                raise
            if isinstance(outcome, Confirmed):
                self.authority.finish_effect(self.snapshot, operation_id, outcome.value)
                return outcome.value
            if kind == "github-run-rerun" and outcome is Absent:
                if self.authority.drop_effect(self.snapshot, operation_id):
                    return {"returncode": 1, "stdout": ""}
                raise PendingEffect(f"{kind} changed before reconciliation")
            if details.get("action") == "run-cancel":
                self.authority.drop_effect(self.snapshot, operation_id)
                raise PendingEffect(f"{kind} is pending reconciliation")
            if (kind == "github-timeline"
                    and self.authority.retry_pending_timeline_effect(
                        self.snapshot, operation_id, TIMELINE_RETRY_AFTER_MS
                    )):
                try:
                    value = send()
                except Exception as exc:
                    raise PendingEffect(f"{kind} has an unconfirmed outcome") from exc
                self.authority.finish_effect(self.snapshot, operation_id, value)
                return value
        raise PendingEffect(f"{kind} is pending reconciliation")

    def command(self, argv, run, *, operation_id, reconcile=None):
        """Publish a GitHub CLI mutation. Never persist the command's body or stderr.

        Replay returns the public object URL/ID when available. Mutations that
        need a structured response use a typed operation with its own observer.
        """
        args = list(map(str, argv))
        digest = hashlib.sha256(json.dumps(args, ensure_ascii=False).encode("utf-8")).hexdigest()

        def send():
            proc = run()
            if proc.returncode:
                raise PendingEffect(f"GitHub mutation returned an error (exit {proc.returncode})")
            value = (proc.stdout or "").strip()
            public = re.fullmatch(r"(?:[0-9]{1,20}|https://github\.com/[\w.-]+/[\w.-]+/"
                                  r"(?:pull|issues|actions/runs)/[0-9]+(?:#issuecomment-[0-9]+)?)", value)
            return {"stdout": value + "\n" if public else "", "returncode": proc.returncode}

        result = self.perform(operation_id, "github-command", {"argv_sha256": digest}, send, reconcile)
        return subprocess.CompletedProcess(args, result["returncode"], result["stdout"], "")


def _option(argv, *names):
    for i, arg in enumerate(argv):
        if arg in names and i + 1 < len(argv):
            return argv[i + 1]
    return None


def _pr_receipt(url, repo):
    pattern = r"https://github\.com/" + re.escape(repo) + r"/pull/[1-9][0-9]*"
    if not isinstance(url, str) or not re.fullmatch(pattern, url, re.IGNORECASE):
        return Unknown
    return Confirmed({"stdout": url + "\n", "returncode": 0})


def matches_publisher(row, intent):
    """Identify the principal recorded before dispatch, including across a controller change."""
    user = row.get("user") or {}
    login = str(user.get("login") or "").casefold()
    if app := intent.get("app_slug"):
        via = (row.get("performed_via_github_app") or {}).get("slug")
        return via == app or (user.get("type") == "Bot" and login == f"{app}[bot]".casefold())
    return bool(login) and login == str(intent.get("login") or "").casefold()


def _find_created_pr(details):
    from urllib.parse import urlencode

    import github

    repo, branch = details["repository"], details["head"]
    query = urlencode({"state": "all", "head": repo.split("/")[0] + ":" + branch, "base": details["base"], "per_page": 100})
    response = github.run(["api", f"repos/{repo}/pulls?{query}", "--paginate", "--slurp"], check=True)
    rows = [pr for page in json.loads(response.stdout) for pr in page]
    matches = [pr for pr in rows
               if matches_publisher(pr, details) and details["marker"] in (pr.get("body") or "").splitlines()
               and pr["base"]["ref"] == details["base"] and pr["head"]["ref"] == branch
               and ((pr["head"].get("repo") or {}).get("full_name") or "").lower() == repo.lower()]
    if len(matches) != 1:
        # A row with this marker that does not match in full, such as another account's, is not proof of absence.
        return Unknown if any(details["marker"] in (pr.get("body") or "") for pr in rows) else Absent
    return _pr_receipt(matches[0].get("html_url"), repo)


def create_pull_request(publisher, argv, run, *, operation_id, app_slug=None, env=None, lookup=_find_created_pr):
    """Attach a durable operation marker so another controller can find a lost create response."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    args = list(map(str, argv))
    repo = _option(args, "-R", "--repo")
    head, base = _option(args, "--head"), _option(args, "--base")
    if (not repo or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not head or not base or ":" in head
            or args[1:3] != ["pr", "create"]):
        raise ValueError("shared PR creation requires the repository, same-repository head and base")
    body_flags = {"--body-file", "-F", "--body", "-b"}
    positions = [i for i, arg in enumerate(args) if arg in body_flags]
    if len(positions) != 1 or positions[0] + 1 >= len(args):
        raise ValueError("shared PR creation requires one explicit body")
    pos = positions[0]
    body = args[pos + 1]
    if args[pos] in {"--body-file", "-F"}:
        if body == "-":
            raise ValueError("shared PR creation requires a replayable body")
        body = Path(body).read_text()
    call = args[:pos] + args[pos + 2:]
    marker = hashlib.sha256(json.dumps([repo, head, base, operation_id]).encode()).hexdigest()
    details = {"repository": repo, "head": head, "base": base, "marker": f"<!-- pr-chain-create:{marker} -->"}
    if app_slug:
        details["app_slug"] = app_slug
    else:
        import github
        user = github.run(["api", "user"], env=env, check=True)
        details["login"] = json.loads(user.stdout)["login"]

    def send():
        with TemporaryDirectory(prefix="pr-chain-create-") as tmp:
            path = Path(tmp) / "body.md"
            path.write_text(body.rstrip() + "\n\n" + details["marker"] + "\n")
            proc = run([*call, "--body-file", str(path)])
        receipt = _pr_receipt((proc.stdout or "").strip(), repo)
        if proc.returncode or receipt is Unknown:
            raise PendingEffect("PR creation requires receipt reconciliation")
        return receipt.value

    result = publisher.perform(operation_id, "github-pr-create", details, send, lookup)
    return subprocess.CompletedProcess(args, result["returncode"], result["stdout"], "")


def _state_details(argv, repo):
    """Describe only commands with one externally observable desired state."""
    from pathlib import Path

    args = list(map(str, argv))
    if len(args) < 4 or _option(args, "-R", "--repo") != repo:
        return None
    group, sub = args[1:3]
    # Only acknowledge the exact single effect described below. A compound
    # command may have succeeded partway and needs its own reconciliation.
    allowed = {
        ("label", "create"): {"--color", "-c", "--description", "-d", "--force"},
        ("pr", "edit"): {"--add-label", "--remove-label", "--body-file", "-F", "--base", "--title"},
        ("issue", "edit"): {"--add-label", "--remove-label", "--body-file", "-F"},
        ("pr", "ready"): {"--undo"}, ("pr", "close"): set(), ("issue", "close"): set(), ("run", "cancel"): set(),
    }
    if (group, sub) not in allowed:
        return None
    flags = allowed[group, sub] | {"-R", "--repo"}
    seen = set()
    i = 4
    while i < len(args):
        flag = args[i]
        if flag not in flags or flag in seen:
            return None
        seen.add(flag)
        i += 1 if flag in {"--force", "--undo"} else 2
    if i != len(args):
        return None
    if group == "label" and sub == "create":
        return {"repository": repo, "action": "label-create", "name": args[3],
                "color": _option(args, "--color", "-c"), "description": _option(args, "--description", "-d")}
    if group not in ("pr", "issue", "run") or not args[3].isdigit():
        return None
    details = {"repository": repo, "number": int(args[3])}
    if group == "run":
        return {**details, "action": "run-cancel"}
    if sub == "edit":
        add, remove = _option(args, "--add-label"), _option(args, "--remove-label")
        body = _option(args, "--body-file", "-F")
        base = _option(args, "--base") if group == "pr" else None
        if base:  # a stacked pull request moves to the configured base (#764); never together with another effect
            return None if add or remove or body or "--title" in args else {**details, "action": "base", "base": base}
        if group == "pr" and "--title" in args:
            return None if add or remove or body else {**details, "action": "title", "title": _option(args, "--title")}
        if body and body != "-" and not add and not remove:
            digest = hashlib.sha256(Path(body).read_text().encode()).hexdigest()
            return {**details, "action": "body", "sha256": digest}
        if (add or remove) and not body:
            return {**details, "action": "labels", "add": add.split(",") if add else [],
                    "remove": remove.split(",") if remove else []}
    if group == "pr" and sub == "ready":
        return {**details, "action": "ready", "draft": "--undo" in args}
    if sub == "close" and not any(flag in args for flag in ("--comment", "-c", "--delete-branch", "-d")):
        return {**details, "action": "close"}
    return None


def _observe_state(details, *, env=None):
    from urllib.parse import quote

    import github

    base = "repos/" + details["repository"]
    action = details["action"]
    if action == "run-cancel":
        try:
            row = json.loads(github.run(["api", f"{base}/actions/runs/{details['number']}"], env=env, check=True).stdout)
        except github.NotFound:
            return Unknown
        return Confirmed({"returncode": 0, "stdout": ""}) if row.get("status") == "completed" else Unknown
    if action == "label-create":
        path = f"{base}/labels/{quote(details['name'], safe='')}"
    else:
        collection = "pulls" if action in ("ready", "base") else "issues"
        path = f"{base}/{collection}/{details['number']}"
    try:
        row = json.loads(github.run(["api", path], env=env, check=True).stdout)
    except github.NotFound:
        return Unknown
    if action == "label-create":
        done = row["name"] == details["name"] and all(
            value is None or (str(row.get(key) or "").lower() == value.lower() if key == "color"
                              else row.get(key) == value) for key, value in
            (("color", details["color"]), ("description", details["description"])))
    elif action == "labels":
        labels = {entry["name"] for entry in row["labels"]}
        done = labels.issuperset(details["add"]) and labels.isdisjoint(details["remove"])
    elif action == "ready":
        done = row["draft"] is details["draft"]
    elif action == "base":
        done = row["base"]["ref"] == details["base"]
    elif action == "title":
        done = row.get("title") == details["title"]
    elif action == "body":
        done = hashlib.sha256((row.get("body") or "").encode()).hexdigest() == details["sha256"]
    else:
        done = row["state"] == "closed"
    return Confirmed({"returncode": 0, "stdout": ""}) if done else Unknown


def _run_rerun_number(argv, repo):
    args = list(map(str, argv))
    if len(args) < 7 or args[:3] != ["gh", "run", "rerun"] or not args[3].isdigit():
        return None
    seen_repo = False
    seen_failed = False
    index = 4
    while index < len(args):
        if args[index] in ("-R", "--repo") and not seen_repo and index + 1 < len(args):
            seen_repo = args[index + 1] == repo
            if not seen_repo:
                return None
            index += 2
        elif args[index] == "--failed" and not seen_failed:
            seen_failed = True
            index += 1
        else:
            return None
    return int(args[3]) if seen_repo and seen_failed else None


def _read_run(details, *, env=None):
    base = "repos/" + details["repository"]
    row = json.loads(github.run(
        ["api", f"{base}/actions/runs/{details['run_id']}"], env=env, check=True
    ).stdout)
    if not isinstance(row, dict):
        raise TypeError("GitHub returned an invalid workflow run")
    return row


def _observe_run_rerun(details, *, env=None):
    try:
        row = _read_run(details, env=env)
    except github.NotFound:
        return Unknown
    attempt = row.get("run_attempt")
    if type(attempt) is not int:
        return Unknown
    if attempt > details["run_attempt"]:
        return Confirmed({"returncode": 0, "stdout": ""})
    if attempt == details["run_attempt"]:
        return Absent
    return Unknown


def _legacy_command_rerun(details, repository, started_at_utc_ms):
    """Find an older generic command effect that was exactly a workflow rerun."""
    if not isinstance(details, dict):
        return Unknown
    digest = details.get("argv_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    matches = []
    page = 1
    while True:
        query = f"repos/{repository}/actions/runs?per_page=100"
        if page > 1:
            query += f"&page={page}"
        payload = json.loads(github.run(["api", query], check=True).stdout)
        if isinstance(payload, dict) and isinstance(payload.get("workflow_runs"), list):
            rows = payload["workflow_runs"]
        elif isinstance(payload, dict) and type(payload.get("id")) is int:
            rows = [payload]
        elif isinstance(payload, list):
            rows = payload
        else:
            return None
        for row in rows:
            if not isinstance(row, dict) or type(row.get("id")) is not int:
                continue
            row_data = row.get("repository")
            row_repository = row_data.get("full_name") if isinstance(row_data, dict) else repository
            row_repository = row_repository or repository
            if not isinstance(row_repository, str) or row_repository.casefold() != repository.casefold():
                continue
            argv = ["gh", "run", "rerun", str(row["id"]), "-R", row_repository, "--failed"]
            candidate = hashlib.sha256(json.dumps(argv, ensure_ascii=False).encode("utf-8")).hexdigest()
            if candidate == digest:
                matches.append((row_repository, row))
        if matches or len(rows) < 100:
            break
        page += 1
    if len(matches) != 1:
        return Unknown
    row_repository, row = matches[0]
    current_attempt = row.get("run_attempt")
    if type(current_attempt) is not int or current_attempt < 1:
        return Unknown
    baseline_attempt = 1
    if current_attempt > 1:
        if type(started_at_utc_ms) is not int or started_at_utc_ms < 1:
            return Unknown
        missing_timestamp = False
        for attempt_number in range(1, current_attempt + 1):
            attempt = json.loads(github.run(
                ["api", f"repos/{row_repository}/actions/runs/{row['id']}/attempts/{attempt_number}"], check=True
            ).stdout)
            if not isinstance(attempt, dict):
                return Unknown
            started_at = attempt.get("run_started_at") or attempt.get("created_at")
            if not isinstance(started_at, str):
                missing_timestamp = True
                continue
            try:
                attempt_started_at_utc_ms = int(
                    datetime.fromisoformat(started_at).timestamp() * 1000
                )
            except (OverflowError, ValueError):
                return Unknown
            if attempt_started_at_utc_ms <= started_at_utc_ms:
                baseline_attempt = attempt_number
            else:
                break
        if missing_timestamp:
            return Unknown
    return _observe_run_rerun({
        "repository": row_repository,
        "run_id": row["id"],
        "run_attempt": baseline_attempt,
    })


def publish_run_rerun(publisher, argv, send, *, repo, operation_id, env=None):
    run_id = _run_rerun_number(argv, repo)
    if run_id is None:
        return publisher.command(argv, send, operation_id=operation_id)
    details = {"repository": repo, "run_id": run_id}
    try:
        current = _read_run(details, env=env)
    except github.NotFound:
        return subprocess.CompletedProcess(argv, 1, "", "workflow run was not found")
    if current.get("status") != "completed" or current.get("conclusion") == "success":
        return subprocess.CompletedProcess(argv, 0, "", "")
    attempt = current.get("run_attempt")
    if type(attempt) is not int:
        raise RuntimeError("GitHub did not return the workflow run attempt required for rerun reconciliation")
    details["run_attempt"] = attempt

    def dispatch():
        result = send()
        if result.returncode:
            raise PendingEffect("GitHub run rerun returned an error")
        return {"returncode": 0, "stdout": ""}

    result = publisher.perform(
        operation_id, "github-run-rerun", details, dispatch,
        lambda value: _observe_run_rerun(value, env=env),
    )
    return subprocess.CompletedProcess(argv, result["returncode"], result["stdout"], "")


def publish_state_change(publisher, argv, send, *, repo, operation_id, env=None):
    if list(map(str, argv))[1:3] == ["run", "rerun"]:
        return publish_run_rerun(publisher, argv, send, repo=repo, operation_id=operation_id, env=env)
    details = _state_details(argv, repo)
    if details is None:
        return publisher.command(argv, send, operation_id=operation_id)
    def dispatch():
        code = send().returncode
        if code and details["action"] != "run-cancel":
            raise PendingEffect("GitHub state change requires reconciliation")
        return {"returncode": code, "stdout": ""}
    result = publisher.perform(operation_id, "github-state", details, dispatch,
                               lambda d: _observe_state(d, env=env))
    return subprocess.CompletedProcess(argv, result["returncode"], result["stdout"], "")


def _log_dropped(dropped, snapshot, pending):
    if dropped:
        action = pending.get("details", {}).get("action") or pending["kind"]
        log.warning("#%s: GitHub does not show the %s and its worker is gone; dropped so a later run decides again",
                    snapshot.record.resource.number, action)
    return dropped


def reconcile_pending_publication(authority, snapshot, github_config, *, visibility_request=None, resend=False, own_run=None):
    """Resume any supported pending GitHub write by reading the provider's state.

    ``resend`` may repeat a lost label and drop a lost comment or batch request once the worker is gone. ``own_run`` lets
    the run that holds the operation lock do that at once for its own label or status comment (#906).
    """
    pending = snapshot.record.pending_effect
    if pending and pending["kind"] in {"stage-label", "stage-comment", "issue-fields", "label-definition"}:
        from shared_visibility import reconcile_pending

        if visibility_request is not None:
            return reconcile_pending(authority, snapshot, github_config, request=visibility_request, resend=resend, own_run=own_run)
        return reconcile_pending(authority, snapshot, github_config, resend=resend, own_run=own_run)
    return reconcile_pending_command(authority, snapshot, resend=resend)


def reconcile_pending_command(authority, snapshot, *, lookup=_find_created_pr, resend=False):
    """Confirm a create by marker, repository, branch and base without sending a second create.

    With ``resend``, a batch request GitHub does not have is dropped once every member's worker is gone, so a later
    pass plans the batch again (#729). An approval, status or ready change GitHub does not show is dropped the same
    way, alone or in a batch: repeating one is harmless. A merge is never dropped here (#1166).
    """
    pending = snapshot.record.pending_effect
    if not pending:
        return True
    kind = pending.get("kind")
    if kind not in (
            "github-pr-create", "github-land", "github-timeline", "github-state", "github-run-rerun",
            "github-command",
    ):
        return False
    if kind != "github-command" and snapshot.record.resource.repository != pending["details"]["repository"]:
        return False
    try:
        if kind == "github-command":
            outcome = _legacy_command_rerun(
                pending["details"], snapshot.record.resource.repository, pending.get("started_at_utc_ms")
            )
        elif kind == "github-run-rerun":
            outcome = _observe_run_rerun(pending["details"])
        elif kind == "github-state":
            outcome = _observe_state(pending["details"])
        elif kind == "github-land":
            from shared_landing import observe
            outcome = observe({"base": authority.default_branch, **pending["details"]})
        elif kind == "github-timeline":
            from shared_timeline import observe
            outcome = observe(pending["details"])
        else:
            outcome = lookup(pending["details"])
    except (Exception, github.Limited):
        if kind == "github-state" and pending["details"].get("action") == "run-cancel":
            outcome = Unknown
        else:
            raise
    group = pending.get("batch")
    unsent = (kind == "github-land" and pending["details"]["action"] in ("approve", "status", "ready")
              and not isinstance(outcome, Confirmed))
    lost = resend and (unsent or (outcome is Absent and bool(group)))
    if kind in {"github-command", "github-run-rerun"} and outcome is Absent:
        return authority.drop_effect(snapshot, pending["operation_id"])
    if not isinstance(outcome, Confirmed) and not lost:
        if pending["kind"] == "github-state" and pending["details"].get("action") == "run-cancel":
            if group:
                from shared_authority import ResourceIdentity, ResourceKind
                from shared_batch import BatchPublisher
                snapshots = []
                for number, generation in group:
                    member = authority.read(ResourceIdentity(snapshot.record.resource.repository, ResourceKind.PR, number))
                    if member is None or member.record.generation != generation:
                        return False
                    snapshots.append(member)
                return BatchPublisher(authority, snapshots).authority.drop_effect(None, pending["operation_id"])
            return authority.drop_effect(snapshot, pending["operation_id"])
        return (pending["kind"] == "github-timeline"
                and authority.expire_pending_timeline_effect(
                    snapshot, pending["operation_id"], TIMELINE_RETRY_AFTER_MS
                ))
    if group:
        from shared_authority import ResourceIdentity, ResourceKind
        from shared_batch import BatchPublisher
        snapshots = []
        for number, generation in group:
            member = authority.read(ResourceIdentity(snapshot.record.resource.repository, ResourceKind.PR, number))
            if member is None or member.record.generation != generation:
                return False
            snapshots.append(member)
        if lost:
            dropped = BatchPublisher(authority, snapshots).authority.drop_effect(
                None, pending["operation_id"], require_workers_gone=True
            )
            return _log_dropped(dropped, snapshot, pending)
        BatchPublisher(authority, snapshots).authority.finish_effect(None, pending["operation_id"], outcome.value)
    elif lost:
        from shared_visibility import worker_gone
        dropped = worker_gone(snapshot.record) and authority.drop_effect(snapshot, pending["operation_id"], unchanged=True)
        return _log_dropped(dropped, snapshot, pending)
    else:
        authority.finish_effect(snapshot, pending["operation_id"], outcome.value)
    return True
