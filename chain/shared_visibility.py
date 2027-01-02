"""Project accepted workflow events onto their GitHub issue and pull request."""
from __future__ import annotations

import hashlib
import json
import time
from contextlib import nullcontext
from urllib.parse import quote

import github
from shared_authority import LostOwnership, ResourceIdentity, ResourceKind
from shared_publisher import (
    Confirmed,
    PendingEffect,
    Publisher,
    Unknown,
    matches_publisher,
    reconcile_pending_publication,
)


# How long a claim must be without a heartbeat before another controller sends its lost label again, or drops its lost
# comment or batch request.
LABEL_RETRY_SECONDS = 3600


def worker_gone(record):
    """The worker has been silent long enough that none of its requests can still reach GitHub."""
    return time.time() * 1000 - record.heartbeat_at_utc_ms >= LABEL_RETRY_SECONDS * 1000


def _request(method, path, body=None, *, pages=False):
    args = ["api", "--method", method, path]
    if pages:
        args.extend(["--paginate", "--slurp"])
    if body is not None:
        args += ["--input", "-"]
    response = github.run(args, input=json.dumps(body) if body is not None else None, check=True)
    data = json.loads(response.stdout) if response.stdout.strip() else None
    if pages:
        return [item for page in data for item in page]
    return data


class Visibility:
    def __init__(self, authority, snapshot, github_config, *, request=_request):
        self.pub = Publisher(authority, snapshot)
        self.record = snapshot.record
        self.config = github_config
        self.request = request
        self._unconfirmed_label_writes = {}

    def event(self, event_id, *, stage=None, message=None, fields=None):
        """Update owned fields/labels and append a deduplicated event to linked timelines."""
        authority = self.pub.authority
        serialize_operation = getattr(authority, "serialize_operation", None)
        serialize_resources = getattr(authority, "serialize_resources", None)

        def batch_resources(pending):
            return {
                ResourceIdentity(self.record.resource.repository, ResourceKind.PR, number)
                for number, _generation in (pending or {}).get("batch", ())
            }

        while True:
            observed = authority.read(self.record.resource)
            pending = observed.record.pending_effect if observed else None
            resources = batch_resources(pending)
            if resources and callable(serialize_resources):
                lock = serialize_resources(resources)
            else:
                lock = (serialize_operation(self.pub.snapshot) if callable(serialize_operation)
                        else nullcontext())
            with lock:
                latest = authority.read(self.record.resource)
                if latest is None or (latest.record.generation, latest.record.run_id) != (
                        self.record.generation, self.record.run_id):
                    raise LostOwnership("ownership changed before publishing the workflow event")
                current_resources = batch_resources(latest.record.pending_effect)
                if current_resources and callable(serialize_resources) and current_resources != resources:
                    continue
                return self._event_locked(event_id, stage, message, fields, latest)

    def _event_locked(self, event_id, stage, message, fields, latest):
        if latest.record.pending_effect and not reconcile_pending_publication(
                self.pub.authority, latest, self.config, visibility_request=self.request, own_run=self.record.run_id):
            raise PendingEffect("previous GitHub operation still requires reconciliation")
        record = latest.record
        resource = record.resource
        if resource.kind == ResourceKind.REPOSITORY:
            return
        event_key = hashlib.sha256(f"{record.generation}/{event_id}".encode()).hexdigest()
        issues = {}
        links = {resource.number}
        label_targets = {resource}
        if resource.kind == ResourceKind.ISSUE:
            issues[resource.number] = record
        for link in record.linked_resources:
            if link.repository != resource.repository or link.kind == resource.kind:
                continue
            other = self.pub.authority.read(link)
            if not other or resource not in other.record.linked_resources:
                continue
            # A PR may be linked to several issues over its lifetime, each with a
            # distinct handoff operation. Require the reciprocal, completed edge
            # for this specific issue instead of comparing the PR's single latest
            # handoff operation ID with every issue's historical operation.
            if resource.kind == ResourceKind.PR:
                if (other.record.handoff_status != "complete"
                        or other.record.handoff_resource != resource):
                    continue
            elif (record.handoff_status != "complete"
                    or record.handoff_resource != link):
                continue
            links.add(link.number)
            label_targets.add(link)
            if link.kind == ResourceKind.ISSUE:
                issues[link.number] = other.record
        for number, issue in issues.items():
            # The issue keeps the ID of its issue claim across handoff. Liveness
            # and checkpoint metadata follow the currently active PR controller.
            data = {
                "claim": issue.claim_id_utc_ms,
                "worker": record.environment_id,
                "heartbeat": record.heartbeat_at_utc_ms,
                "checkpoint": record.checkpoint_oid or issue.checkpoint_oid,
                "pr": resource.number if resource.kind == ResourceKind.PR else None,
                "branch": record.owned_branch_ref.removeprefix("refs/heads/") if record.owned_branch_ref else None,
                "run": record.run_id,
            }
            data.update(fields or {})
            values = []
            for name, value in data.items():
                field_id = self.config.get(name + "_field_id")
                if field_id is not None and value is not None:
                    if self.config.get("issue_field_types", {}).get(name) == "text":
                        value = str(value)
                    values.append({"field_id": field_id, "value": value})
            if values:
                self._fields(f"repos/{resource.repository}/issues/{number}", f"{event_key}/{number}", values)
        if stage not in self.config["stage_labels"]:
            stage = self.config.get("stage_aliases", {}).get(stage, stage)
        if stage in self.config["stage_labels"] or stage == "complete":
            for target in sorted(label_targets, key=lambda item: (item.number, item.kind.value)):
                self._labels(
                    f"repos/{target.repository}/issues/{target.number}",
                    stage,
                    event_key,
                    preserve_needs_person=target.kind == ResourceKind.PR,
                )
        if message:
            details = f"Environment `{record.environment_id}` · run `{record.run_id}`"
            if record.checkpoint_oid:
                details += f" · checkpoint `{record.checkpoint_oid}`"
            for number in sorted(links):
                self._comment(f"repos/{resource.repository}/issues/{number}", event_key, message + "\n\n" + details)

    def _fields(self, base, event_key, values):
        path = base + "/issue-field-values"
        expected = {v["field_id"]: v["value"] for v in values}

        def observe(_):
            actual = {v["issue_field_id"]: v["value"] for v in self.request("GET", path, pages=True)}
            if all(actual.get(k) == v for k, v in expected.items()):
                return Confirmed(True)
            return Unknown

        def update():
            self.request("POST", path, {"issue_field_values": values})
            if not isinstance(observe(None), Confirmed):
                raise PendingEffect("issue field update was not visible after publication")
            return True

        if isinstance(observe(None), Confirmed):
            return
        self.pub.perform(event_key + "/fields", "issue-fields", {"path": path, "values": values}, update, observe)

    def _labels(self, base, stage, event_key, *, preserve_needs_person):
        labels = self.config["stage_labels"]
        desired = labels.get(stage)
        # Only this configuration's labels are owned by the chain. Removing one by
        # name preserves unrelated labels added by a person between these requests.
        path = base + "/labels"
        def present():
            return {row["name"].casefold() for row in self.request("GET", path, pages=True)}

        actual = present()
        managed = {
            value for key, value in labels.items()
            if key != "needs_person" or not preserve_needs_person
        }
        if stage == "needs_person":
            managed.add(desired)
        # Add the new stage before clearing its predecessor. A failed creation
        # or lost response leaves the previous stage visible until recovery.
        for name in sorted(managed, key=lambda label: (label != desired, label)):
            adding = name == desired
            if (name.casefold() in actual) == adding:
                continue
            action = "add" if adding else "remove"
            label_key = hashlib.sha256(f"{name}/{action}".encode()).hexdigest()
            operation_id = f"{event_key}/label/{base.rsplit('/', 1)[-1]}/{label_key}"
            self._label(path, name, adding, present, operation_id)

    def _ensure_label(self, name):
        path = f"repos/{self.record.resource.repository}/labels"
        definition = _label_definition(self.request, path, name)
        if not isinstance(definition, Confirmed) or not definition.value:
            if not self.pub.authority.verify(self.record.resource, self.record.generation, self.record.run_id):
                raise LostOwnership("ownership changed while a stage label was checked")
            self.request("POST", path, {"name": name, "color": "ededed"})

    def _label(self, path, name, adding, present, operation_id):
        """Send one label change directly; a repeated ambiguity records a fence for a possibly late request."""
        record, rows, fault, write_attempted = self.record, None, None, False
        try:
            if not self.pub.authority.verify(record.resource, record.generation, record.run_id):
                raise LostOwnership("ownership changed before a stage label was written")
            if adding:
                self._ensure_label(name)
                if not self.pub.authority.verify(record.resource, record.generation, record.run_id):
                    raise LostOwnership("ownership changed while a stage label was prepared")
                write_attempted = True
                rows = self.request("POST", path, {"labels": [name]})
            else:
                write_attempted = True
                rows = self.request("DELETE", path + "/" + quote(name, safe=""))
        except LostOwnership:
            raise
        except Exception as exc:  # noqa: BLE001 -- the answer was lost or refused; what GitHub shows decides
            fault = exc
        # GitHub answers both requests with the labels that are there now.
        try:
            shown = {row["name"].casefold() for row in rows} if isinstance(rows, list) else present()
        except Exception as exc:  # noqa: BLE001 -- a failed read cannot settle an ambiguous write
            fault = fault or exc
            shown = None
        if shown is not None and (name.casefold() in shown) == adding:
            self._unconfirmed_label_writes.pop(operation_id, None)
            return
        if write_attempted:
            failures = self._unconfirmed_label_writes.get(operation_id, 0) + 1
            self._unconfirmed_label_writes[operation_id] = failures
            if failures > 1:
                self.pub.authority.begin_effect(
                    self.pub.snapshot,
                    operation_id,
                    "stage-label",
                    {"path": path, "label": name, "action": "add" if adding else "remove"},
                )
        raise PendingEffect("GitHub has not confirmed the stage label") from fault

    def _comment(self, base, event_key, message):
        path = base + "/comments"
        digest = hashlib.sha256(f"{base}/{event_key}".encode()).hexdigest()
        marker = f"<!-- pr-chain-event:{digest} -->"
        text = github.scrub(message).strip() + "\n\n" + marker
        operation_id = event_key + "/comment/" + base.rsplit("/", 1)[-1]

        details = {"path": path, "marker": marker}
        if app := self.config.get("publisher_app_slug"):
            details["app_slug"] = app
        else:
            details["login"] = self.request("GET", "user")["login"]

        def observe(intent):
            return _observe_comment(self.request, path, marker, intent)

        def post():
            return self.request("POST", path, {"body": text})["id"]

        self.pub.perform(operation_id, "stage-comment", details, post, observe)


def _label_definition(request, path, name):
    try:
        row = request("GET", path + "/" + quote(name, safe=""))
    except github.NotFound:
        return Confirmed(False)
    return Confirmed(True) if isinstance(row, dict) and str(row.get("name")).casefold() == name.casefold() else Unknown


def _observe_comment(request, path, marker, intent):
    for row in request("GET", path, pages=True):
        if matches_publisher(row, intent) and row.get("body", "").endswith(marker):
            return Confirmed(row["id"])
    return Unknown


def reconcile_pending(authority, snapshot, github_config, *, request=_request, resend=False, own_run=None):
    """Confirm an interrupted projection on its resource or linked timeline by a read.

    With ``resend``, once its worker is gone, a label change that GitHub does not show is sent again and a comment it does
    not have is dropped (#729). A dry run never asks.

    ``own_run`` is the run ID of a caller that holds the claim's operation lock. The lock spans a whole request, so a write
    of that run has ended, and there is no hour to wait for (#906). A takeover never inherits an open write.
    """
    pending = snapshot.record.pending_effect
    if not pending:
        return True
    kind, details = pending["kind"], pending["details"]
    resource = snapshot.record.resource
    ended = own_run == snapshot.record.run_id or (resend and worker_gone(snapshot.record))
    links = {resource.number}
    links.update(r.number for r in snapshot.record.linked_resources if r.repository == resource.repository)
    suffix = {"stage-label": "labels", "issue-fields": "issue-field-values", "stage-comment": "comments"}.get(kind)
    path = details.get("path")
    if kind == "label-definition" and path == f"repos/{resource.repository}/labels":
        outcome = _label_definition(request, path, details["label"])
    elif suffix is None or path not in {f"repos/{resource.repository}/issues/{n}/{suffix}" for n in links}:
        return False
    elif kind == "stage-comment":
        outcome = _observe_comment(request, path, details["marker"], details)
        if outcome is Unknown and ended:
            return authority.drop_effect(snapshot, pending["operation_id"], unchanged=True)
    elif kind == "stage-label":
        adding = details["action"] == "add"

        def present():
            return details["label"].casefold() in {row["name"].casefold() for row in request("GET", path, pages=True)}

        shown = present() == adding
        if ended and not shown:
            current = authority.read(resource)  # the worker may have moved on since this snapshot
            if current is not None and current.oid == snapshot.oid:
                # Adding or removing one label twice has the same result as doing it once, unlike posting a comment.
                if adding:
                    request("POST", path, {"labels": [details["label"]]})
                else:
                    request("DELETE", path + "/" + quote(details["label"], safe=""))
                shown = present() == adding
        outcome = Confirmed(True) if shown else Unknown
    else:
        fields = {row["issue_field_id"]: row["value"] for row in request("GET", path, pages=True)}
        outcome = Confirmed(True) if all(fields.get(item["field_id"]) == item["value"]
                                         for item in details["values"]) else Unknown
    if not isinstance(outcome, Confirmed):
        return False
    authority.finish_effect(snapshot, pending["operation_id"], outcome.value)
    return True
