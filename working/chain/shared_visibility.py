"""Project accepted workflow events onto their GitHub issue and pull request."""
from __future__ import annotations

import hashlib
import json
import re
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
PERSON_STAGES = {"needs_person", "human_gate"}  # the run waits for a person, who hears of a new comment but not of an edit
COMMENT_ROOM = 60000  # characters; GitHub takes 65,536 in one comment

# The routine events of a run. They share one comment that is edited, and wrote() tells them from a person's feedback.
ROUTINE = (r"(?:confirmed checkpoint for (?:issue|pr) #\d+|"
           r"verified shared ownership for (?:issue|pr) #\d+|"
           r"worker heartbeat \d+ on (?:issue|pr) #\d+|"
           r"starting .+ at \S+|"
           r"shared run ended with [A-Z0-9-]+: .+)")
_DETAILS = (r"Environment `[^`\n]+` · run `[^`\n]+`(?: · checkpoint `[^`\n]+`)?(?: · \d{4}-\d\d-\d\d \d\d:\d\d UTC)?")
_MARKER = re.compile(r"<!-- pr-chain-event:[0-9a-f]{64} -->(?:\n\n|\Z)")

# What this process knows of GitHub and need not ask again (#731). Keyed by the function that asks.
_LOGIN: dict = {}  # the account's name
_DEFINED: set = set()  # labels the repository has
_UNSHOWN: dict = {}  # (function, comments path) -> id of a comment whose edit history stayed hidden, until a person is told
_SHOWN: dict = {}  # (function, repository) -> whether GitHub shows there what an edit of a comment replaced
_DATE = re.compile(r" · \d{4}-\d\d-\d\d \d\d:\d\d UTC(?=\n\n<!-- pr-chain-event:)")
UNSHOWN_NOTE = ("<!-- agent-note -->\nGitHub did not show the edit history of [the status comment](#issuecomment-{number}) after an "
                "update. If you had just added text there and it is missing now, it is in that history: open the word \"edited\" at "
                "the top of the comment.")
_STATUS: dict = {}  # (function, path, generation, run) -> [id, text, node id] of that run's status comment


def wrote(body):
    """Whether `body` is nothing but routine events of this module."""
    *events, rest = _MARKER.split(body)
    return bool(events) and not rest and all(re.fullmatch(ROUTINE + r"\n\n" + _DETAILS + r"\n\n", e, re.DOTALL) for e in events)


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
                self.pub.authority, latest, self.config, visibility_request=self.request):
            raise PendingEffect("previous GitHub operation still requires reconciliation")
        record = latest.record
        resource = record.resource
        if resource.kind == ResourceKind.REPOSITORY:
            return
        event_key = hashlib.sha256(f"{record.generation}/{event_id}".encode()).hexdigest()
        issues = {}
        links = {resource.number}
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
        alone = stage in PERSON_STAGES or bool(message) and not re.fullmatch(ROUTINE, message, re.DOTALL)
        if stage not in self.config["stage_labels"]:
            stage = self.config.get("stage_aliases", {}).get(stage, stage)
        if stage in self.config["stage_labels"] or stage == "complete":
            for number in sorted(links):
                self._labels(f"repos/{resource.repository}/issues/{number}", event_key, stage)
        if message:
            details = f"Environment `{record.environment_id}` · run `{record.run_id}`"
            if record.checkpoint_oid:
                details += f" · checkpoint `{record.checkpoint_oid}`"
            details += time.strftime(" · %Y-%m-%d %H:%M UTC", time.gmtime())  # an edited comment shows no time per event
            for number in sorted(links):
                self._comment(f"repos/{resource.repository}/issues/{number}", event_key, message + "\n\n" + details, alone=alone)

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

    def _labels(self, base, event_key, stage):
        labels = self.config["stage_labels"]
        desired = labels.get(stage)
        # Only this configuration's labels are owned by the chain. Removing one by
        # name preserves unrelated labels added by a person between these requests.
        path = base + "/labels"
        def present():
            return {row["name"].casefold() for row in self.request("GET", path, pages=True)}

        actual = present()
        managed = {value for key, value in labels.items() if key != "needs_person"}
        if stage == "needs_person":
            managed.add(desired)
        # Add the new stage before clearing its predecessor. A failed creation
        # or lost response leaves the previous stage visible until recovery.
        for name in sorted(managed, key=lambda label: (label != desired, label)):
            adding = name == desired
            if (name.casefold() in actual) == adding:
                continue
            if adding:
                self._ensure_label(event_key, name)
            self._label(path, event_key, name, adding, present)

    def _ensure_label(self, event_key, name):
        path = f"repos/{self.record.resource.repository}/labels"
        known = (self.request, path, name.casefold())
        if known in _DEFINED:
            return

        def observe(_):
            return _label_definition(self.request, path, name)

        if isinstance(observe(None), Confirmed):
            _DEFINED.add(known)
            return

        def create():
            row = self.request("POST", path, {"name": name, "color": "ededed"})
            if not isinstance(row, dict) or str(row.get("name")).casefold() != name.casefold():
                raise PendingEffect("repository label creation requires reconciliation")
            return True

        key = hashlib.sha256(name.casefold().encode()).hexdigest()
        self.pub.perform(f"{event_key}/define/{key}", "label-definition",
                         {"path": path, "label": name}, create, observe)
        _DEFINED.add(known)

    def _label(self, path, event_key, name, adding, present):
        action = "add" if adding else "remove"
        details = {"path": path, "label": name, "action": action}

        def observe(_):
            return Confirmed(True) if (name.casefold() in present()) == adding else Unknown

        def update():
            if adding:
                labels = self.request("POST", path, {"labels": [name]})
                if not isinstance(labels, list) or not any(row["name"].casefold() == name.casefold() for row in labels):
                    raise PendingEffect("GitHub has not confirmed the stage label")
            else:
                self.request("DELETE", path + "/" + quote(name, safe=""))
            return True

        number = path.split("/")[-2]
        label_id = hashlib.sha256(name.encode()).hexdigest()
        self.pub.perform(f"{event_key}/{number}/{action}/{label_id}", "stage-label", details, update, observe)

    def _comment(self, base, event_key, message, *, alone=False):
        """Add the event to this run's status comment. The run posts that comment once and then edits it: GitHub limits new
        comments most, and an edit notifies nobody (#731). `alone`: a person has to see this one, so it is posted anew."""
        path = base + "/comments"
        digest = hashlib.sha256(f"{base}/{event_key}".encode()).hexdigest()
        marker = f"<!-- pr-chain-event:{digest} -->"
        text = github.scrub(message).strip() + "\n\n" + marker
        operation_id = event_key + "/comment/" + base.rsplit("/", 1)[-1]

        details = {"path": path, "marker": marker}
        if app := self.config.get("publisher_app_slug"):
            details["app_slug"] = app
        else:
            if self.request not in _LOGIN:
                _LOGIN[self.request] = self.request("GET", "user")["login"]
            details["login"] = _LOGIN[self.request]
        run = (self.request, path, self.record.generation, self.record.run_id)

        def observe(intent):
            return _observe_comment(self.request, path, marker, intent)

        def post():
            self._tell_unshown(path)
            known = None if alone else _STATUS.pop(run, None)  # kept only when the outcome is known: a lost edit is not written over
            checked = False
            if known and not alone:
                rows = self.request("GET", path, pages=True)
                checked = True
                current = next((row for row in rows if row.get("id") == known[0]), None)
                if not current or not isinstance(current.get("body"), str):
                    known = None
                elif current["body"] != known[1]:
                    known = [current["id"], current["body"], current.get("node_id")] if wrote(current["body"]) else None
            if not known and not alone and not checked:
                run_text = f"Environment `{self.record.environment_id}` · run `{self.record.run_id}`"
                rows = self.request("GET", path, pages=True)
                known = next(([row["id"], row["body"], row.get("node_id")] for row in rows
                              if matches_publisher(row, details) and isinstance(row.get("body"), str)
                              and run_text in row["body"] and wrote(row["body"])), None)
            if known and marker in known[1]:
                _STATUS[run] = known
                return known[0]
            if known and len(known[1]) + len(text) < COMMENT_ROOM and self._shows_edits(known[2]):
                body = known[1] + "\n\n" + text
                try:
                    if self._edit(path, known[0], known[1], body):
                        known[1] = body
                        _STATUS[run] = known
                        return known[0]
                except github.NotFound:
                    pass  # someone deleted it
            place = (self.request, self.record.resource.repository)
            first = text if alone or place in _SHOWN else _DATE.sub("", text)
            row = self.request("POST", path, {"body": first})
            if first != text:  # one edit at once, before anybody can have added text, shows whether later ones are safe
                try:
                    edited = self.request("PATCH", f"repos/{self.record.resource.repository}/issues/comments/{row['id']}", {"body": text})
                    _SHOWN[place] = _replaced_text(self.request, edited, text, first) is not None
                except github.GitHubError:
                    pass  # the event is told; the next comment tries again
            if not alone and _SHOWN.get(place):
                _STATUS[run] = [row["id"], text, row.get("node_id")]
            return row["id"]

        self.pub.perform(operation_id, "stage-comment", details, post, observe)

    def _shows_edits(self, node):
        """Whether GitHub shows here what an edit replaces. A comment that was edited before proves it. Without that proof
        nothing is edited, because a person's text could be lost; the event is posted anew."""
        place = (self.request, self.record.resource.repository)
        if place not in _SHOWN and _edit_texts(self.request, node):
            _SHOWN[place] = True
        return _SHOWN.get(place, False)

    def _tell_unshown(self, comments):
        """Say on the pull request that an update may have hidden a person's text. A refused note is sent with the next event."""
        if number := _UNSHOWN.get((self.request, comments)):
            try:
                self.request("POST", comments, {"body": UNSHOWN_NOTE.format(number=number)})
                del _UNSHOWN[self.request, comments]
            except github.GitHubError:
                pass

    def _edit(self, comments, number, before, body):
        """Write `body` over the text `before` of a comment. GitHub cannot refuse an edit because a person changed the comment
        since the last look, so the edit history shows what this one replaced: a person's text is put back, and the result
        is False. When the history is suddenly hidden, a person's text may be hidden too: a comment of its own says so, and
        this process edits no more comments."""
        path, kept = f"repos/{self.record.resource.repository}/issues/comments/{number}", True
        for _ in range(5):  # a person can edit again while their text is put back
            replaced = _replaced_text(self.request, self.request("PATCH", path, {"body": body}), body, before)
            if replaced is None:
                _SHOWN[self.request, self.record.resource.repository] = False
                _UNSHOWN[self.request, comments] = number
                self._tell_unshown(comments)
            if replaced in (None, before):
                break
            before, body, kept = body, replaced, False
        return kept


def _edit_texts(request, node):
    """The newest three texts of a comment that was edited, newest first; nothing when GitHub does not show them."""
    query = "query($id: ID!) { node(id: $id) { ... on IssueComment { userContentEdits(first: 3) { nodes { diff } } } } }"
    try:
        answer = request("POST", "graphql", {"query": query, "variables": {"id": node}}) if node else {}
        return [edit["diff"] for edit in answer["data"]["node"]["userContentEdits"]["nodes"]]
    except (github.GitHubError, KeyError, TypeError):
        return []


def _replaced_text(request, row, body, before):
    """The text that the edit which wrote `body` replaced. None when that is not known after three looks. `before` also when a
    person has edited the comment since: their text stands, and nothing was lost under it."""
    node = row.get("node_id") if isinstance(row, dict) else None
    for _ in range(3 if node else 0):
        texts = _edit_texts(request, node)
        if texts[:1] == [body] and len(texts) > 1:
            return texts[1]
        if texts[1:] == [body, before]:
            return before
    return None


def _label_definition(request, path, name):
    try:
        row = request("GET", path + "/" + quote(name, safe=""))
    except github.NotFound:
        return Unknown
    return Confirmed(True) if isinstance(row, dict) and str(row.get("name")).casefold() == name.casefold() else Unknown


def _observe_comment(request, path, marker, intent):
    for row in request("GET", path, pages=True):
        if matches_publisher(row, intent) and row.get("body", "").endswith(marker):
            return Confirmed(row["id"])
    return Unknown


def reconcile_pending(authority, snapshot, github_config, *, request=_request, resend=False):
    """Confirm an interrupted projection on its resource or linked timeline by a read.

    With ``resend``, once its worker is gone, a label change that GitHub does not show is sent again and a comment it does
    not have is dropped (#729). A dry run never asks.
    """
    pending = snapshot.record.pending_effect
    if not pending:
        return True
    kind, details = pending["kind"], pending["details"]
    resource = snapshot.record.resource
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
        if outcome is Unknown and resend and worker_gone(snapshot.record):
            return authority.drop_effect(snapshot, pending["operation_id"], unchanged=True)
    elif kind == "stage-label":
        adding = details["action"] == "add"

        def present():
            return details["label"].casefold() in {row["name"].casefold() for row in request("GET", path, pages=True)}

        shown = present() == adding
        if resend and not shown and worker_gone(snapshot.record):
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
