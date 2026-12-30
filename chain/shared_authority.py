"""Shared, Git-backed ownership state for issue and pull-request work.

This module is the publisher-side authority primitive.  It deliberately does
not call issue or pull-request APIs: callers must route those effects through a
single trusted publisher.  The Git transport uses atomic pushes with an exact
lease for every ref, so both state and associated branch/checkpoint refs move
or fail together.

The standard Git transport is useful with GitHub remotes as well as disposable
bare repositories.  A GitHub repository's rulesets, permissions and support
for atomic pushes still need to be configured and verified for the deployment.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import wraps
from inspect import signature
from pathlib import Path
from typing import Any, Protocol

if __package__:
    from . import procs
else:
    import procs

SCHEMA_VERSION = 1
ZERO_OID = "0" * 40
CLAIM_REF_PREFIX = "refs/heads/pr-chain-state"
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/+~-]{0,199}$")


GITHUB_RESET_SECONDS = 3600  # GitHub primary rate limits reset hourly
GIT_TIMEOUT_RC = 124  # returncode a timed-out _git(check=False) call reports
GIT_TIMEOUT_SECONDS = 60  # ponytail: one wall-clock ceiling for every git call; a healthy transfer slower than this gets cut, add per-call timeouts then
RETRY_PAUSES = (1, 3)  # seconds before the second and the third try of a remote read or an exact ref push that failed


class SharedAuthorityError(RuntimeError):
    """Base class for authority and transport failures."""


class RefStoreError(SharedAuthorityError):
    """The remote ref state could not be read or safely changed."""


class UnknownRefOutcome(RefStoreError):
    """A write could not be reconciled to success or a definite conflict."""


class ClaimConflict(SharedAuthorityError):
    """Another owner or lifecycle state prevents the requested transition."""


class LostOwnership(ClaimConflict):
    """The requested generation is no longer authoritative."""


class PendingEffect(ClaimConflict):
    """An unresolved publisher effect must be reconciled before proceeding."""


class ClaimLifecycle(str, Enum):
    CLAIMED = "claimed"
    WORKING = "working"
    WAITING = "waiting"
    STALE = "stale"
    TRANSFERRING = "transferring"
    COMPLETE = "complete"
    RELEASED = "released"


class ResourceKind(str, Enum):
    ISSUE = "issue"
    PR = "pr"
    REPOSITORY = "repository"


@dataclass(frozen=True, slots=True)
class ResourceIdentity:
    """A typed GitHub issue or pull-request identity in ``owner/repo``."""

    repository: str
    kind: ResourceKind
    number: int | None = None

    def __post_init__(self) -> None:
        if not _REPOSITORY_RE.fullmatch(self.repository):
            raise ValueError("repository must be a GitHub owner/name pair")
        object.__setattr__(self, "repository", self.repository.lower())
        if not isinstance(self.kind, ResourceKind):
            object.__setattr__(self, "kind", ResourceKind(self.kind))
        if self.kind == ResourceKind.REPOSITORY:
            if self.number not in (None, 0):
                raise ValueError("repository scope does not have a resource number")
            object.__setattr__(self, "number", None)
        elif isinstance(self.number, bool) or not isinstance(self.number, int) or self.number < 1:
            raise ValueError("issue/PR number must be a positive integer")

    def to_dict(self) -> dict[str, Any]:
        return {"repository": self.repository, "kind": self.kind.value, "number": self.number}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ResourceIdentity:
        number = value.get("number")
        return cls(
            str(value["repository"]),
            ResourceKind(value["kind"]),
            number,
        )

    @property
    def ref(self) -> str:
        if self.kind == ResourceKind.REPOSITORY:
            return f"{CLAIM_REF_PREFIX}/repository"
        return f"{CLAIM_REF_PREFIX}/{self.kind.value}-{self.number}"


@dataclass(frozen=True, slots=True)
class ClaimRecord:
    """Versioned authoritative resource state stored in a unique Git commit."""

    resource: ResourceIdentity
    claim_id_utc_ms: int
    generation: str
    run_id: str
    environment_id: str
    lifecycle: ClaimLifecycle = ClaimLifecycle.CLAIMED
    heartbeat_sequence: int = 0
    heartbeat_at_utc_ms: int = 0
    stage: str | None = None
    checkpoint_ref: str | None = None
    checkpoint_oid: str | None = None
    checkpoint_operation_id: str | None = None
    owned_branch_ref: str | None = None
    pending_effect: dict[str, Any] | None = None
    effect_results: dict[str, Any] = field(default_factory=dict)
    handoff_operation_id: str | None = None
    handoff_resource: ResourceIdentity | None = None
    handoff_branch: str | None = None
    handoff_status: str | None = None
    linked_resources: tuple[ResourceIdentity, ...] = ()
    wake_condition: str | None = None
    wake_updated_at_utc_ms: int | None = None
    park_reason: str | None = None
    operation_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "resource": self.resource.to_dict(),
            "claim_id_utc_ms": self.claim_id_utc_ms,
            "generation": self.generation,
            "run_id": self.run_id,
            "environment_id": self.environment_id,
            "lifecycle": self.lifecycle.value,
            "heartbeat_sequence": self.heartbeat_sequence,
            "heartbeat_at_utc_ms": self.heartbeat_at_utc_ms,
            "stage": self.stage,
            "checkpoint_ref": self.checkpoint_ref,
            "checkpoint_oid": self.checkpoint_oid,
            "checkpoint_operation_id": self.checkpoint_operation_id,
            "owned_branch_ref": self.owned_branch_ref,
            "pending_effect": self.pending_effect,
            "effect_results": self.effect_results,
            "handoff_operation_id": self.handoff_operation_id,
            "handoff_resource": self.handoff_resource.to_dict() if self.handoff_resource else None,
            "handoff_branch": self.handoff_branch,
            "handoff_status": self.handoff_status,
            "linked_resources": [item.to_dict() for item in self.linked_resources],
            "wake_condition": self.wake_condition,
            "wake_updated_at_utc_ms": self.wake_updated_at_utc_ms,
            "park_reason": self.park_reason,
            "operation_id": self.operation_id,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ClaimRecord:
        if int(value.get("schema_version", -1)) != SCHEMA_VERSION:
            raise RefStoreError(f"unsupported shared claim schema: {value.get('schema_version')!r}")
        try:
            return cls(
                resource=ResourceIdentity.from_dict(value["resource"]),
                claim_id_utc_ms=int(value["claim_id_utc_ms"]),
                generation=str(value["generation"]),
                run_id=str(value["run_id"]),
                environment_id=str(value["environment_id"]),
                lifecycle=ClaimLifecycle(value["lifecycle"]),
                heartbeat_sequence=int(value.get("heartbeat_sequence", 0)),
                heartbeat_at_utc_ms=int(value.get("heartbeat_at_utc_ms", 0)),
                stage=value.get("stage"),
                checkpoint_ref=value.get("checkpoint_ref"),
                checkpoint_oid=value.get("checkpoint_oid"),
                checkpoint_operation_id=value.get("checkpoint_operation_id"),
                owned_branch_ref=value.get("owned_branch_ref"),
                pending_effect=value.get("pending_effect"),
                effect_results=dict(value.get("effect_results", {})),
                handoff_operation_id=value.get("handoff_operation_id"),
                handoff_resource=(
                    ResourceIdentity.from_dict(value["handoff_resource"])
                    if value.get("handoff_resource") else None
                ),
                handoff_branch=value.get("handoff_branch"),
                handoff_status=value.get("handoff_status"),
                linked_resources=tuple(
                    ResourceIdentity.from_dict(item) for item in value.get("linked_resources", [])
                ),
                wake_condition=value.get("wake_condition"),
                wake_updated_at_utc_ms=(
                    int(value["wake_updated_at_utc_ms"])
                    if value.get("wake_updated_at_utc_ms") is not None
                    else None
                ),
                park_reason=value.get("park_reason"),
                operation_id=str(value.get("operation_id", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RefStoreError(f"malformed shared claim record: {exc}") from exc


@dataclass(frozen=True, slots=True)
class ClaimSnapshot:
    record: ClaimRecord
    oid: str
    ref: str


@dataclass(frozen=True, slots=True)
class EffectStatus:
    operation_id: str
    pending: bool
    completed: bool
    started: bool = False
    result: Any = None


@dataclass(frozen=True, slots=True)
class StaleObservation:
    """A per-observer monotonic observation persisted across CLI processes."""

    resource: ResourceIdentity
    oid: str
    generation: str
    heartbeat_sequence: int
    observed_since_monotonic: float
    last_observed_monotonic: float
    ready_at_monotonic: float
    observation_token: str
    takeover_operation_id: str
    takeover_generation: str


@dataclass(frozen=True, slots=True)
class HandoffSnapshot:
    operation_id: str
    issue: ClaimSnapshot
    pull_request: ClaimSnapshot
    skipped_resources: tuple[ResourceIdentity, ...] = ()


class RefStore(Protocol):
    """Minimal object/ref transport required by :class:`SharedAuthority`."""

    def read_ref(self, ref: str) -> str | None: ...

    def read_record(self, oid: str) -> ClaimRecord: ...

    def write_record(self, record: ClaimRecord, parent_oid: str | None = None) -> str: ...

    def compare_and_swap(
        self,
        updates: Mapping[str, tuple[str | None, str | None]],
        *,
        allowed_refs: tuple[str, ...] = (),
    ) -> bool: ...


def _kill_and_reap(proc: subprocess.Popen[str]) -> None:
    """Kill git's process group, reap git, and close our pipe ends."""
    # ponytail: a setsid() descendant outlives this kill; add a session or cgroup sweep if they pile up
    procs.kill_group(proc.pid, signal.SIGKILL)
    # No communicate() after the kill: a descendant still holding the pipes would stall this call until it exits.
    proc.wait()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()

def run_git(command: list[str], *, input_text: str | None = None, text: bool = True) -> subprocess.CompletedProcess:
    """Run a git command that may talk to a remote: bounded, never prompting, and fully killed on timeout.

    A timeout returns returncode GIT_TIMEOUT_RC with the reason in stderr; it never raises TimeoutExpired.
    """
    env = dict(os.environ)
    # Abort a stalled HTTP transfer (under 1000 bytes/s for 30 s) instead of waiting on a dead connection.
    env.setdefault("GIT_HTTP_LOW_SPEED_LIMIT", "1000")
    env.setdefault("GIT_HTTP_LOW_SPEED_TIME", "30")
    # Unattended: never prompt on a terminal or through an ssh askpass program. No GIT_SSH_COMMAND default,
    # which would override a host's core.sshCommand; the timeout bounds anything else.
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env["SSH_ASKPASS_REQUIRE"] = "never"  # forced: an inherited "force" would open an askpass nobody answers
    # Own process group, so a timeout also kills git's transport child (git-remote-https, ssh).
    proc = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        env=env,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input_text, timeout=GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        _kill_and_reap(proc)
        message = f"git {' '.join(command[3:6])} timed out after {GIT_TIMEOUT_SECONDS}s"
        return subprocess.CompletedProcess(command, GIT_TIMEOUT_RC, "" if text else b"",
                                           message if text else message.encode())
    except BaseException:
        _kill_and_reap(proc)
        raise
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def _parse_observation_json_int(value: str) -> int | str:
    try:
        return int(value)
    except ValueError:
        return value



class GitPushRefStore:
    """Git object/ref store using remote atomic push and exact old-value leases.

    ``repo_path`` is a checkout (or bare repository) that has the target remote
    objects available locally.  A regular remote named ``origin`` can point at
    GitHub; tests use a separate disposable bare repository.  No GitHub API is
    called and no repository is mutated unless a caller invokes a mutator.
    """

    def __init__(
        self,
        repo_path: str | os.PathLike[str],
        remote: str = "origin",
        *,
        staging_prefix: str = "refs/heads/pr-chain-staging/",
    ) -> None:
        self.repo_path = Path(repo_path).resolve()
        self.remote = remote
        self.staging_prefix = staging_prefix
        self._cache_prefix = "refs/pr-chain-cache"
        self._fetch_lock = threading.RLock()
        if not self.repo_path.exists():
            raise ValueError(f"Git repository path does not exist: {self.repo_path}")
        result = self._git("rev-parse", "--git-dir", check=False)
        if result.returncode != 0:
            raise ValueError(f"not a Git repository: {self.repo_path}")
        if not remote:
            raise ValueError("remote must be a configured Git remote")
        git_path = self._git("rev-parse", "--git-path", "pr-chain-observations.json").stdout.strip()
        self.observation_store_path = Path(git_path)
        if not self.observation_store_path.is_absolute():
            self.observation_store_path = self.repo_path / self.observation_store_path
        self.observation_store_path = self.observation_store_path.resolve()

    def _git(self, *args: str, input_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        command = ["git", "-C", str(self.repo_path), *args]
        result = run_git(command, input_text=input_text)
        if result.returncode == GIT_TIMEOUT_RC and check:
            raise RefStoreError(result.stderr)
        if check and result.returncode:
            raise RefStoreError(
                f"git {' '.join(args[:3])} failed ({result.returncode}): "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        return result

    def _read_remote(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run a git read and repeat it after a network fault (#913). A push has its own rule in compare_and_swap."""
        for pause in (*RETRY_PAUSES, None):
            result = self._git(*args, check=False)
            if result.returncode in (0, GIT_TIMEOUT_RC) or pause is None:  # a timeout has waited a minute already
                return result
            time.sleep(pause)

    @staticmethod
    def _check_ref(ref: str) -> None:
        result = subprocess.run(
            ["git", "check-ref-format", ref], text=True, capture_output=True, check=False
        )
        if result.returncode:
            raise ValueError(f"invalid Git ref: {ref}")

    def read_ref(self, ref: str) -> str | None:
        self._check_ref(ref)
        result = self._read_remote("ls-remote", "--refs", self.remote, ref)
        if result.returncode:
            raise RefStoreError(
                f"could not read {ref} from {self.remote}: {result.stderr.strip()}"
            )
        lines = [line.split("\t", 1) for line in result.stdout.splitlines() if "\t" in line]
        matches = [oid for oid, name in lines if name == ref]
        if len(matches) > 1:
            raise RefStoreError(f"remote returned duplicate values for {ref}")
        if not matches:
            return None
        oid = matches[0]
        # ls-remote reports an object name, not its contents. Fetch through a
        # private local cache ref so an independent clone can read a claim
        # written by another machine without ever trusting its local cache.
        self._fetch_ref_object(ref, oid)
        return oid

    def list_refs(self, pattern: str) -> dict[str, str]:
        if not pattern.startswith(f"{CLAIM_REF_PREFIX}/") or not pattern.endswith("/*"):
            raise ValueError("shared ref pattern must be below the claim namespace and end in /*")
        result = self._git("ls-remote", "--refs", self.remote, pattern, check=False)
        if result.returncode:
            raise RefStoreError(f"could not list shared refs on {self.remote}: {result.stderr.strip()}")
        refs = {}
        for line in result.stdout.splitlines():
            if "\t" not in line:
                continue
            oid, ref = line.split("\t", 1)
            if not ref.startswith(f"{CLAIM_REF_PREFIX}/"):
                raise RefStoreError(f"remote returned an out-of-scope shared ref: {ref}")
            self._check_ref(ref)
            if ref in refs:
                raise RefStoreError(f"remote returned duplicate values for {ref}")
            refs[ref] = oid
        return refs

    def read_records(self, pattern: str) -> dict[str, ClaimRecord]:
        refs = self.list_refs(pattern)
        if not refs:
            return {}
        cache_pattern = "refs/pr-chain-cache/steward/*"
        result = self._git("fetch", "--no-tags", self.remote, f"+{pattern}:{cache_pattern}", check=False)
        if result.returncode:
            raise RefStoreError(f"could not fetch shared refs from {self.remote}: {result.stderr.strip()}")
        records = {}
        for ref, oid in refs.items():
            record = self.read_record(oid)
            if record.resource.ref != ref:
                raise RefStoreError(f"state at {ref} names another resource")
            records[ref] = record
        return records

    def list_checkpoint_refs(self) -> dict[str, str]:
        """List the checkpoint namespace in one remote read."""
        pattern = f"{self.staging_prefix}*"
        result = self._read_remote("ls-remote", "--refs", self.remote, pattern)
        if result.returncode:
            raise RefStoreError(
                f"could not list checkpoint refs from {self.remote}: {result.stderr.strip()}"
            )
        found = {}
        for line in result.stdout.splitlines():
            parts = line.split("\t", 1)
            if len(parts) != 2 or not parts[1].startswith(self.staging_prefix):
                continue
            oid, ref = parts
            if not _valid_oid(oid):
                raise RefStoreError(f"remote returned an invalid object ID for {ref}")
            if ref in found:
                raise RefStoreError(f"remote returned duplicate values for {ref}")
            found[ref] = oid
        return found

    def read_checkpoint_ref_oid(self, ref: str) -> str | None:
        """Read one checkpoint ref without fetching its usually large commit."""
        self._check_ref(ref)
        if not ref.startswith(self.staging_prefix):
            raise ValueError(f"ref is outside the checkpoint namespace: {ref}")
        result = self._read_remote("ls-remote", "--refs", self.remote, ref)
        if result.returncode:
            raise RefStoreError(
                f"could not read checkpoint ref from {self.remote}: {result.stderr.strip()}"
            )
        matches = [
            parts[0]
            for line in result.stdout.splitlines()
            if len(parts := line.split("\t", 1)) == 2 and parts[1] == ref
        ]
        if len(matches) > 1:
            raise RefStoreError(f"remote returned duplicate values for {ref}")
        if not matches:
            return None
        if not _valid_oid(matches[0]):
            raise RefStoreError(f"remote returned an invalid object ID for {ref}")
        return matches[0]

    def delete_checkpoint_refs(
        self,
        expected_refs: Mapping[str, str],
    ) -> tuple[set[str], str | None]:
        """Delete at most 50 checkpoint refs with leases on their claim refs."""
        if not expected_refs:
            return set(), None
        checkpoint_refs = {
            ref: expected for ref, expected in expected_refs.items()
            if not ref.startswith(f"{CLAIM_REF_PREFIX}/")
        }
        claim_refs = {
            ref: expected for ref, expected in expected_refs.items()
            if ref.startswith(f"{CLAIM_REF_PREFIX}/")
        }
        if not checkpoint_refs:
            return set(), None
        if len(checkpoint_refs) > 50:
            raise ValueError("a checkpoint cleanup push may delete at most 50 refs")
        for ref, expected in checkpoint_refs.items():
            self._check_ref(ref)
            if not ref.startswith(self.staging_prefix):
                raise ValueError(f"checkpoint cleanup cannot delete ref outside its namespace: {ref}")
            if not _valid_oid(expected):
                raise ValueError(f"checkpoint cleanup has an invalid expected object ID for {ref}")

        for ref, expected in claim_refs.items():
            self._check_ref(ref)
            if not _valid_oid(expected):
                raise ValueError(f"checkpoint cleanup has an invalid expected claim object ID for {ref}")

        lease_args = [
            f"--force-with-lease={ref}:{expected}"
            for ref, expected in sorted({**checkpoint_refs, **claim_refs}.items())
        ]
        claim_specs = [f"{expected}:{ref}" for ref, expected in sorted(claim_refs.items())]
        checkpoint_specs = [f":{ref}" for ref in sorted(checkpoint_refs)]
        dry_run = self._git(
            "push", "--dry-run", "--porcelain", *lease_args, self.remote,
            *claim_specs, *checkpoint_specs, check=False,
        )
        rejected = set()
        for line in dry_run.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) >= 2 and fields[0] == "!":
                target = fields[1].partition(":")[2]
                if target:
                    rejected.add(target)
        if dry_run.returncode and not rejected:
            detail = dry_run.stderr.strip() or dry_run.stdout.strip() or "git push dry-run failed"
            return set(), detail[-240:]

        rejected_claims = rejected & claim_refs.keys()
        checkpoint_claims = {
            ref: f"{CLAIM_REF_PREFIX}/{ref[len(self.staging_prefix):].split('/', 1)[0]}"
            for ref in checkpoint_refs
        }
        remaining_claims = {
            ref: expected for ref, expected in claim_refs.items()
            if ref not in rejected
        }
        remaining_refs = {
            ref: expected for ref, expected in checkpoint_refs.items()
            if (
                ref not in rejected
                and checkpoint_claims[ref] in remaining_claims
                and checkpoint_claims[ref] not in rejected_claims
            )
        }
        if not remaining_refs:
            detail = dry_run.stderr.strip() or dry_run.stdout.strip()
            return set(), detail[-240:] if detail else None

        lease_args = [
            f"--force-with-lease={ref}:{expected}"
            for ref, expected in sorted({**remaining_refs, **remaining_claims}.items())
        ]
        claim_specs = [f"{expected}:{ref}" for ref, expected in sorted(remaining_claims.items())]
        checkpoint_specs = [f":{ref}" for ref in sorted(remaining_refs)]
        command = ["push", "--porcelain", "--atomic", *lease_args, self.remote]
        command.extend(claim_specs)
        command.extend(checkpoint_specs)
        pushed = self._git(*command, check=False)
        if pushed.returncode == GIT_TIMEOUT_RC:
            raise UnknownRefOutcome(
                f"checkpoint deletion push to {self.remote} timed out: {pushed.stderr.strip()}"
            )

        deleted = set()
        for line in pushed.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) >= 2 and fields[0] == "-" and fields[1].startswith(":"):
                ref = fields[1][1:]
                if ref in remaining_refs:
                    deleted.add(ref)
        if pushed.returncode == 0:
            detail = dry_run.stderr.strip() or dry_run.stdout.strip()
            return set(remaining_refs), detail[-240:] if detail else None
        detail = pushed.stderr.strip() or pushed.stdout.strip() or "git push rejected the deletion"
        return deleted, detail[-240:]

    def commit_time_utc_ms(self, oid: str) -> int:
        if not _valid_oid(oid):
            raise RefStoreError(f"invalid commit object ID: {oid!r}")
        result = self._git("show", "-s", "--format=%ct", oid)
        try:
            return int(result.stdout.strip()) * 1000
        except ValueError as exc:
            raise RefStoreError(f"commit {oid} has an invalid timestamp") from exc

    def pending_effect_started_at_utc_ms(self, oid: str, operation_id: str) -> int | None:
        if not _valid_oid(oid):
            raise RefStoreError(f"invalid commit object ID: {oid!r}")
        result = self._git(
            "log", "--first-parent", "--format=%H", "--fixed-strings",
            f"--grep=pr-chain shared state {operation_id}", oid, check=False,
        )
        if result.returncode:
            raise RefStoreError(f"could not inspect claim history for effect {operation_id!r}")
        for candidate in result.stdout.splitlines():
            pending = self.read_record(candidate).pending_effect
            if pending is not None and pending.get("operation_id") == operation_id:
                return self.commit_time_utc_ms(candidate)
        return None

    def read_record(self, oid: str) -> ClaimRecord:
        value = self.read_json(oid, "record.json")
        return ClaimRecord.from_dict(value)

    def read_json(self, oid: str, filename: str) -> dict[str, Any]:
        if not _valid_oid(oid):
            raise RefStoreError(f"invalid JSON commit object ID: {oid!r}")
        _validate_json_filename(filename)
        self._ensure_object(oid)
        result = self._git("show", f"{oid}:{filename}", check=False)
        if result.returncode:
            raise RefStoreError(f"commit {oid} has no readable {filename}")
        try:
            value = json.loads(result.stdout)
        except ValueError as exc:
            raise RefStoreError(f"commit {oid} contains invalid JSON at {filename}") from exc
        if not isinstance(value, dict):
            raise RefStoreError(f"commit {oid}:{filename} is not a JSON object")
        return value

    def write_record(self, record: ClaimRecord, parent_oid: str | None = None) -> str:
        return self.write_json(
            record.to_dict(), "record.json", parent_oid=parent_oid,
            message=f"pr-chain shared state {record.operation_id}",
        )

    def write_json(
        self,
        value: Mapping[str, Any],
        filename: str,
        *,
        parent_oid: str | None = None,
        message: str = "pr-chain shared JSON state",
    ) -> str:
        _validate_json_filename(filename)
        body = json.dumps(dict(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        blob = self._git("hash-object", "-w", "--stdin", input_text=body).stdout.strip()
        parts = filename.split("/")
        tree = self._git("mktree", input_text=f"100644 blob {blob}\t{parts[-1]}\n").stdout.strip()
        for directory in reversed(parts[:-1]):
            tree = self._git("mktree", input_text=f"040000 tree {tree}\t{directory}\n").stdout.strip()
        args = ["commit-tree", tree]
        if parent_oid is not None:
            args.extend(("-p", parent_oid))
        commit = self._git(
            "-c", "user.name=pr-chain authority", "-c", "user.email=authority@users.noreply.github.com",
            *args, input_text=message.rstrip() + "\n",
        ).stdout.strip()
        if not _valid_oid(commit):
            raise RefStoreError("Git did not create a valid state commit")
        return commit

    @contextmanager
    def observation_transaction(self):
        """Serialize the local observation decision and write across CLI processes."""
        path = self.observation_store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".txn")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield

    def read_observations(self) -> dict[str, Any]:
        path = self.observation_store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
            try:
                value = json.loads(path.read_text(encoding="utf-8"), parse_int=_parse_observation_json_int)
            except FileNotFoundError:
                return {}
            except (OSError, ValueError) as exc:
                raise RefStoreError(f"could not read local stale-observation state: {exc}") from exc
            if not isinstance(value, dict):
                raise RefStoreError("local stale-observation state is not a JSON object")
            return value

    def write_observations(self, value: Mapping[str, Any]) -> None:
        """Atomically persist observer state outside the Git object database."""
        path = self.observation_store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            self._write_observations_locked(path, value)

    @staticmethod
    def _observer_observation_state(value: Any) -> tuple[int, dict[str, Any]]:
        """Read the versioned shape while accepting records written by older builds."""
        if not isinstance(value, dict):
            raise RefStoreError("stored observations for this observer are malformed")
        if "_epoch" not in value and "observations" not in value:
            return 0, value
        epoch = value.get("_epoch", 0)
        observations = value.get("observations", {})
        if type(epoch) is not int or epoch < 0 or not isinstance(observations, dict):
            raise RefStoreError("stored observation epoch is malformed")
        return epoch, observations

    def update_observations(
        self, observer_id: str, observations: Mapping[str, Any], *, expected_epoch: int = 0
    ) -> int:
        """Persist observations only if no outage invalidated this process's view."""
        path = self.observation_store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                current = json.loads(path.read_text(encoding="utf-8"), parse_int=_parse_observation_json_int)
            except FileNotFoundError:
                current = {}
            except (OSError, ValueError) as exc:
                raise RefStoreError(f"could not read local stale-observation state: {exc}") from exc
            if not isinstance(current, dict):
                raise RefStoreError("local stale-observation state is not a JSON object")
            epoch, _prior = self._observer_observation_state(current.get(observer_id, {}))
            if epoch != expected_epoch:
                raise RefStoreError("stale observation state changed in another CLI process")
            current[observer_id] = {"_epoch": epoch, "observations": dict(observations)}
            self._write_observations_locked(path, current)
            return epoch

    def interrupt_observer_observations(
        self, observer_id: str, resource_key: str | None = None, *, expected_epoch: int = 0
    ) -> tuple[int, bool]:
        """Atomically advance the observer epoch and clear stale continuity."""
        path = self.observation_store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                current = json.loads(path.read_text(encoding="utf-8"), parse_int=_parse_observation_json_int)
            except FileNotFoundError:
                current = {}
            except (OSError, ValueError) as exc:
                raise RefStoreError(f"could not read local stale-observation state: {exc}") from exc
            if not isinstance(current, dict):
                raise RefStoreError("local stale-observation state is not a JSON object")
            epoch, observations = self._observer_observation_state(current.get(observer_id, {}))
            epoch_changed = epoch != expected_epoch
            if resource_key is None:
                observations = {}
            else:
                observations = dict(observations)
                observations.pop(resource_key, None)
            epoch += 1
            current[observer_id] = {"_epoch": epoch, "observations": observations}
            self._write_observations_locked(path, current)
            return epoch, epoch_changed

    @staticmethod
    def _write_observations_locked(path: Path, value: Mapping[str, Any]) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".pr-chain-observations-", dir=path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(dict(value), stream, sort_keys=True, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            os.chmod(path, 0o600)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def compare_and_swap(
        self,
        updates: Mapping[str, tuple[str | None, str | None]],
        *,
        allowed_refs: tuple[str, ...] = (),
    ) -> bool:
        """Atomically push refs, returning false only for a proven CAS conflict.

        A successful push response or a fresh remote read that finds every
        requested target installed is success.  If no target changed and the
        expected values remain, the same push is sent again: it names the exact
        old and new values, so a first one that lands late only makes the second
        one find its goal reached (#913).  A ref that git marks as refused (branch
        policy, a hook) or a second timeout is surfaced as an error at once.
        """
        if not updates:
            raise ValueError("a ref transaction must contain at least one update")
        normalized: dict[str, tuple[str | None, str | None]] = {}
        for ref, (expected, new_oid) in updates.items():
            self._check_ref(ref)
            if not (
                ref.startswith((f"{CLAIM_REF_PREFIX}/", self.staging_prefix))
                or ref in allowed_refs
            ):
                raise ValueError(f"publisher is not authorized to update ref: {ref}")
            if new_oid is None and (
                ref not in allowed_refs
                or ref.startswith((f"{CLAIM_REF_PREFIX}/", self.staging_prefix))
            ):
                raise ValueError("only an explicitly owned branch ref may be deleted")
            if new_oid is not None and not _valid_oid(new_oid):
                raise ValueError(f"invalid new object ID for {ref}")
            if expected is not None and not _valid_oid(expected):
                raise ValueError(f"invalid expected object ID for {ref}")
            if expected == new_oid:
                raise ValueError("no-op ref assertions are not supported by this transport")
            if new_oid is None and expected is None:
                raise ValueError("cannot delete a ref without an exact expected old value")
            normalized[ref] = (expected, new_oid)

        push_args = ["push", "--porcelain", "--atomic"]
        for ref, (expected, _) in sorted(normalized.items()):
            lease = "" if expected is None else expected
            push_args.append(f"--force-with-lease={ref}:{lease}")
        push_args.append(self.remote)
        push_args.extend(
            f"{'' if new_oid is None else new_oid}:{ref}"
            for ref, (_, new_oid) in sorted(normalized.items())
        )
        timeouts = 0
        for pause in (*RETRY_PAUSES, None):
            pushed = self._git(*push_args, check=False)
            if pushed.returncode == 0:
                return True
            timeouts += pushed.returncode == GIT_TIMEOUT_RC

            # Reconcile a dropped response, or establish that an expected-old check
            # failed. Never translate an unrelated server/permission error to false.
            try:
                observed = {ref: self.read_ref(ref) for ref in normalized}
            except RefStoreError as exc:
                if timeouts:
                    raise UnknownRefOutcome(
                        f"push to {self.remote} timed out and the remote could not be re-read"
                    ) from exc
                raise
            if all(observed[ref] == target for ref, (_, target) in normalized.items()):
                return True
            unchanged = all(observed[ref] == expected for ref, (expected, _) in normalized.items())
            # A killed push may still land later, so after a timeout nothing short of
            # the target proves the outcome: only a real rejection is a lost race.
            if not timeouts and not unchanged:
                return False
            refused = any(line.startswith("!") for line in pushed.stdout.splitlines())  # --porcelain marks it so
            if pause is None or not unchanged or refused or timeouts > 1:
                break
            time.sleep(pause)
        details = pushed.stderr.strip() or pushed.stdout.strip() or "no diagnostic"
        raise UnknownRefOutcome(
            f"atomic push to {self.remote} failed while refs remain unchanged: {details}"
        )

    def _fetch_ref_object(self, ref: str, expected_oid: str) -> None:
        key = hashlib.sha256(ref.encode("utf-8")).hexdigest()
        cache_ref = f"{self._cache_prefix}/{key}"
        with self._fetch_lock:
            if self._has_object(expected_oid):
                return
            result = self._read_remote("fetch", "--no-tags", self.remote, f"+{ref}:{cache_ref}")
            if result.returncode and not self._has_object(expected_oid):
                raise RefStoreError(
                    f"could not fetch {ref} from {self.remote}: {result.stderr.strip()}"
                )
            if not self._has_object(expected_oid):
                # The ref may have moved after ls-remote. Re-read rather than
                # interpreting a missing object as an absent claim.
                raise RefStoreError(f"remote ref {ref} moved during read; retry uncached read")

    def _ensure_object(self, oid: str) -> None:
        if self._has_object(oid):
            return
        # read_json is also a public utility for registries that retain an OID
        # from an earlier ref read. Fetch any current state ref and re-check;
        # state commits are parent-linked, so this brings prior objects too.
        result = self._read_remote("ls-remote", "--refs", self.remote, f"{CLAIM_REF_PREFIX}/*")
        if result.returncode:
            raise RefStoreError(f"could not locate JSON commit {oid} on {self.remote}")
        refs = [line.split("\t", 1)[1] for line in result.stdout.splitlines() if "\t" in line]
        for ref in refs:
            self._check_ref(ref)
            current_oid = self.read_ref(ref)
            if current_oid == oid or self._has_object(oid):
                return
        if not self._has_object(oid):
            raise RefStoreError(f"JSON commit {oid} is not reachable from shared state refs")

    def _has_object(self, oid: str) -> bool:
        result = self._git("cat-file", "-e", f"{oid}^{{commit}}", check=False)
        if result.returncode == GIT_TIMEOUT_RC:
            raise RefStoreError(result.stderr)
        return result.returncode == 0


def _valid_oid(value: str) -> bool:
    return len(value) in (40, 64) and all(char in "0123456789abcdef" for char in value.lower())


def _utc_ms() -> int:
    return time.time_ns() // 1_000_000


def _new_id() -> str:
    return str(uuid.uuid4())


def _acquire_operation_id(resource: ResourceIdentity, environment_id: str, run_id: str) -> str:
    raw = json.dumps(
        [resource.to_dict(), environment_id, run_id],
        sort_keys=True,
        separators=(",", ":"),
    )
    return "acquire-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _json_safe(value: Any, *, name: str) -> Any:
    try:
        # Round trip to reject secrets/custom objects that cannot be represented
        # in the public, durable JSON state format.
        return json.loads(json.dumps(value, sort_keys=True, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be JSON serializable") from exc


_RESOURCE_LOCKS: dict[str, threading.RLock] = {}
_RESOURCE_LOCKS_GUARD = threading.Lock()
_RESOURCE_LOCK_DEPTH = threading.local()


def _serialize_resources(*argument_names: str):
    """Serialize local authority transitions without replacing remote CAS."""

    def decorate(method):
        method_signature = signature(method)

        @wraps(method)
        def serialized(self, *args, **kwargs):
            bound = method_signature.bind(self, *args, **kwargs)
            resources: list[ResourceIdentity] = []
            for name in argument_names:
                value = bound.arguments.get(name)
                if name == "linked_issues":
                    candidates = value or ()
                else:
                    candidates = (value,)
                for candidate in candidates:
                    if isinstance(candidate, ResourceIdentity):
                        resources.append(candidate)
                    elif snapshot_resource := getattr(
                        getattr(candidate, "record", None), "resource", None
                    ):
                        resources.append(snapshot_resource)
            with self.serialize_resources(resources):
                return method(self, *args, **kwargs)

        return serialized

    return decorate


class SharedAuthority:
    """Publisher-side ownership state machine over an atomic Git ref store."""

    def __init__(
        self,
        store: RefStore,
        *,
        heartbeat_interval_seconds: float = 900.0,
        missed_heartbeat_count: int = 3,
        verify_delay_seconds: float = 10.0,
        monotonic: Callable[[], float] = time.monotonic,
        utc_ms_clock: Callable[[], int] = _utc_ms,
        sleeper: Callable[[float], None] = time.sleep,
        max_state_retries: int = 8,
        observation_store: Any = None,
        max_observation_gap_seconds: float | None = None,
        observer_id: str = "default",
        observation_store_path: str | os.PathLike[str] | None = None,
        default_branch: str = "main",
    ) -> None:
        if heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat interval must be positive")
        if missed_heartbeat_count < 1:
            raise ValueError("missed heartbeat count must be positive")
        if verify_delay_seconds < 0:
            raise ValueError("verify delay cannot be negative")
        self.store = store
        if not isinstance(default_branch, str) or not default_branch.strip():
            raise ValueError("default branch must be a non-empty Git branch name")
        if subprocess.run(
            ["git", "check-ref-format", "--branch", default_branch],
            capture_output=True,
            check=False,
        ).returncode:
            raise ValueError(f"invalid configured default branch {default_branch!r}")
        self.default_branch = default_branch
        self.heartbeat_interval_seconds = float(heartbeat_interval_seconds)
        self.missed_heartbeat_count = int(missed_heartbeat_count)
        self.verify_delay_seconds = float(verify_delay_seconds)
        self._monotonic = monotonic
        self._utc_ms_clock = utc_ms_clock
        self._sleep = sleeper
        self._max_state_retries = max(1, int(max_state_retries))
        self._observations: dict[ResourceIdentity, StaleObservation] = {}
        self._lock = threading.RLock()
        self._observation_store = observation_store or (
            store if hasattr(store, "read_observations") and hasattr(store, "write_observations") else None
        )
        self._observer_id = str(observer_id or "default")
        self._observation_epoch = 0
        # The default gap is the stale window plus one GitHub hourly reset: a
        # primary-limit block can last until the reset, and takeover still CASes
        # the exact observed revision, so a longer gap costs no safety (#510).
        self._max_observation_gap = float(
            max_observation_gap_seconds
            if max_observation_gap_seconds is not None
            else heartbeat_interval_seconds * missed_heartbeat_count + GITHUB_RESET_SECONDS
        )
        if self._max_observation_gap <= 0:
            raise ValueError("maximum stale-observation gap must be positive")
        if observation_store_path is not None:
            if not hasattr(self._observation_store, "observation_store_path"):
                raise ValueError("custom observation path requires a GitPushRefStore")
            self._observation_store.observation_store_path = Path(observation_store_path).expanduser().resolve()
        self._load_observations()

    @contextmanager
    def serialize_resources(self, resources):
        """Hold same-controller resource locks in stable order.

        Git-backed authorities use an advisory lock beside the local Git state
        directory so sibling controller processes serialize too. Remote
        ownership remains governed by exact-ref CAS; a different host never
        trusts this local lock and still sees the durable pending-effect fence.
        """
        unique = sorted(set(resources), key=lambda resource: resource.ref)
        with ExitStack() as stack:
            for resource in unique:
                stack.enter_context(self._serialize_resource(resource))
            yield

    @contextmanager
    def serialize_operation(self, snapshot):
        """Publisher-facing lock for the resource represented by a snapshot."""
        resource = getattr(getattr(snapshot, "record", None), "resource", None)
        if resource is None:
            raise ValueError("publisher operation requires a claim snapshot")
        with self.serialize_resources((resource,)):
            yield

    @contextmanager
    def _serialize_resource(self, resource: ResourceIdentity):
        if not isinstance(resource, ResourceIdentity):
            raise TypeError("resource serialization requires a ResourceIdentity")
        store_path = getattr(self.store, "observation_store_path", None)
        if store_path is None:
            lock_key = f"store:{id(self.store)}:{resource.ref}"
            lock_path = None
        else:
            lock_dir = Path(store_path).parent / "pr-chain-operation-locks"
            lock_key = str(lock_dir / (hashlib.sha256(resource.ref.encode()).hexdigest() + ".lock"))
            lock_path = Path(lock_key)
        with _RESOURCE_LOCKS_GUARD:
            thread_lock = _RESOURCE_LOCKS.setdefault(lock_key, threading.RLock())
        with thread_lock:
            held = getattr(_RESOURCE_LOCK_DEPTH, "held", None)
            if held is None:
                held = {}
                _RESOURCE_LOCK_DEPTH.held = held
            if lock_key in held:
                held[lock_key] += 1
                try:
                    yield
                finally:
                    held[lock_key] -= 1
                return

            descriptor = None
            try:
                if lock_path is not None:
                    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    if lock_path.parent.is_symlink():
                        raise RefStoreError("authority operation lock directory cannot be a symlink")
                    flags = os.O_CREAT | os.O_RDWR
                    if hasattr(os, "O_CLOEXEC"):
                        flags |= os.O_CLOEXEC
                    if hasattr(os, "O_NOFOLLOW"):
                        flags |= os.O_NOFOLLOW
                    descriptor = os.open(lock_path, flags, 0o600)
                    if not os.path.isfile(lock_path):
                        raise RefStoreError("authority operation lock is not a regular file")
                    fcntl.flock(descriptor, fcntl.LOCK_EX)
                held[lock_key] = 1
                yield
            finally:
                held.pop(lock_key, None)
                if descriptor is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                    os.close(descriptor)

    @classmethod
    def from_config(
        cls,
        config: Mapping[str, Any] | Any,
        repo_path: str | os.PathLike[str],
        remote: str | None = None,
    ) -> SharedAuthority:
        """Build a Git transport from a dict/config object with safe defaults."""
        if not isinstance(config, Mapping):
            candidate = getattr(config, "SHARED_CONFIG", None)
            config = candidate
        shared = config.get("shared_authority", config.get("shared", {}))
        if not isinstance(shared, Mapping):
            raise TypeError("shared authority config must be a mapping")
        workflow = config.get("workflow", config)
        if not isinstance(workflow, Mapping):
            workflow = {}
        parallel_services = workflow.get("parallel_services", {})
        heartbeat = parallel_services.get("heartbeat", {}) if isinstance(parallel_services, Mapping) else {}
        verification = workflow.get("ownership_verification", {})
        if not isinstance(heartbeat, Mapping):
            heartbeat = {}
        if not isinstance(verification, Mapping):
            verification = {}
        settings = config.get("settings", {})
        paths = settings.get("paths", {}) if isinstance(settings, Mapping) else {}
        if not isinstance(paths, Mapping):
            paths = {}
        repo_settings = settings.get("repo", {}) if isinstance(settings, Mapping) else {}
        if not isinstance(repo_settings, Mapping):
            repo_settings = {}
        environment = config.get("environment", {})
        if not isinstance(environment, Mapping):
            environment = {}
        heartbeat_interval = float(
            shared.get("heartbeat_interval_seconds", heartbeat.get("interval_seconds", 900))
        )
        missed_count = int(
            shared.get("missed_heartbeat_count", heartbeat.get("missed_before_stale", 3))
        )
        observation_path = shared.get("observation_store_path", paths.get("observation_store_path"))
        return cls(
            GitPushRefStore(repo_path, remote or str(shared.get("remote", "origin"))),
            heartbeat_interval_seconds=heartbeat_interval,
            missed_heartbeat_count=missed_count,
            verify_delay_seconds=float(
                shared.get("verify_delay_seconds", verification.get("wait_seconds", 10))
            ),
            max_observation_gap_seconds=float(
                shared.get(
                    "max_observation_gap_seconds",
                    heartbeat_interval * missed_count + GITHUB_RESET_SECONDS,
                )
            ),
            observer_id=str(
                shared.get("observer_id", shared.get("environment_id", environment.get("id", "default")))
            ),
            observation_store_path=observation_path,
            default_branch=str(repo_settings.get("default_branch", "main")),
        )

    def read(self, resource: ResourceIdentity) -> ClaimSnapshot | None:
        """Read the authoritative ref uncached; errors are never treated as empty."""
        oid = self.store.read_ref(resource.ref)
        if oid is None:
            return None
        record = self.store.read_record(oid)
        if record.resource != resource:
            raise RefStoreError(f"state at {resource.ref} names another resource")
        return ClaimSnapshot(record, oid, resource.ref)

    @_serialize_resources("resource")
    def acquire(
        self,
        resource: ResourceIdentity,
        environment_id: str,
        run_id: str,
        *,
        claim_id_utc_ms: int | None = None,
        operation_id: str | None = None,
        expected_oid: str | None = None,
        allow_released: bool = False,
        wake_condition_satisfied: bool = False,
        owned_branch_ref: str | None = None,
    ) -> ClaimSnapshot:
        """Acquire an absent resource, or reclaim an explicitly eligible revision.

        Reacquiring a released/waiting record requires the caller to supply the
        exact revision it evaluated and to assert the relevant eligibility or
        wake condition. Active claims cannot be replaced by this method.
        """
        _validate_identity_text(environment_id, "environment_id")
        _validate_identity_text(run_id, "run_id")
        op_id = operation_id or _acquire_operation_id(resource, environment_id, run_id)
        _validate_identity_text(op_id, "operation_id")
        current = self.read(resource)
        if owned_branch_ref is not None:
            _validate_owned_branch_ref(owned_branch_ref, self.default_branch)
        if current is not None:
            if current.record.operation_id == op_id:
                if current.record.run_id == run_id and current.record.environment_id == environment_id:
                    return current
                raise ClaimConflict("operation ID was already used by another claim")
            if current.record.pending_effect is not None:
                raise PendingEffect("a pending publisher effect blocks reacquisition")
            if current.oid != expected_oid:
                raise ClaimConflict("reacquisition requires the exact observed revision")
            if current.record.lifecycle == ClaimLifecycle.RELEASED:
                if not allow_released:
                    raise ClaimConflict("released resource requires an eligibility check")
            elif current.record.lifecycle == ClaimLifecycle.WAITING:
                if not wake_condition_satisfied:
                    raise ClaimConflict("parked resource requires its wake condition")
                if current.record.handoff_status == "pending":
                    raise PendingEffect("pending issue-to-PR handoff must be reconciled before waking")
            else:
                raise ClaimConflict(f"resource is already {current.record.lifecycle.value}")
        elif expected_oid is not None:
            raise ClaimConflict("expected revision exists but resource ref is absent")

        checkpoint_ref = current.record.checkpoint_ref if current else None
        checkpoint_oid = current.record.checkpoint_oid if current else None
        checkpoint_operation_id = current.record.checkpoint_operation_id if current else None
        if current and current.record.lifecycle in (ClaimLifecycle.RELEASED, ClaimLifecycle.WAITING):
            read_checkpoint_oid = getattr(self.store, "read_checkpoint_ref_oid", None)
            if (
                not checkpoint_ref
                or not checkpoint_oid
                or not checkpoint_operation_id
                or (
                    callable(read_checkpoint_oid)
                    and read_checkpoint_oid(checkpoint_ref) != checkpoint_oid
                )
            ):
                checkpoint_ref = checkpoint_oid = checkpoint_operation_id = None

        generation = _new_id()
        now = self._utc_ms_clock()
        visible_id = now if claim_id_utc_ms is None else int(claim_id_utc_ms)
        if visible_id < 1:
            raise ValueError("claim_id_utc_ms must be a positive UTC millisecond value")
        record = ClaimRecord(
            resource=resource,
            claim_id_utc_ms=visible_id,
            generation=generation,
            run_id=run_id,
            environment_id=environment_id,
            lifecycle=ClaimLifecycle.CLAIMED,
            stage=current.record.stage if current else None,
            heartbeat_at_utc_ms=now,
            checkpoint_ref=checkpoint_ref,
            checkpoint_oid=checkpoint_oid,
            checkpoint_operation_id=checkpoint_operation_id,
            owned_branch_ref=owned_branch_ref or (current.record.owned_branch_ref if current else None),
            handoff_operation_id=current.record.handoff_operation_id if current else None,
            handoff_resource=current.record.handoff_resource if current else None,
            handoff_branch=current.record.handoff_branch if current else None,
            handoff_status=current.record.handoff_status if current else None,
            linked_resources=current.record.linked_resources if current else (),
            wake_condition=None,
            wake_updated_at_utc_ms=None,
            park_reason=None,
            operation_id=op_id,
        )
        new_oid = self.store.write_record(record, current.oid if current else None)
        if not self.store.compare_and_swap({resource.ref: (current.oid if current else None, new_oid)}):
            latest = self.read(resource)
            if latest and latest.record.operation_id == op_id:
                return latest
            raise ClaimConflict("another contender won the claim")
        return ClaimSnapshot(record, new_oid, resource.ref)

    def verify(self, resource: ResourceIdentity, generation: str, run_id: str) -> bool:
        snapshot = self.read(resource)
        return bool(
            snapshot
            and snapshot.record.generation == generation
            and snapshot.record.run_id == run_id
            and snapshot.record.lifecycle in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        )

    def verify_after_delay(
        self,
        resource: ResourceIdentity,
        generation: str,
        run_id: str,
        *,
        delay_seconds: float | None = None,
    ) -> bool:
        delay = self.verify_delay_seconds if delay_seconds is None else float(delay_seconds)
        if delay < 0:
            raise ValueError("delay cannot be negative")
        self._sleep(delay)
        return self.verify(resource, generation, run_id)

    def heartbeat(
        self,
        resource: ResourceIdentity,
        generation: str,
        run_id: str,
        *,
        sequence: int | None = None,
        stage: str | None = None,
        operation_id: str | None = None,
    ) -> ClaimSnapshot:
        op_id = operation_id or _new_id()
        for _ in range(self._max_state_retries):
            current = self._require_owner(resource, generation, run_id)
            if current.record.operation_id == op_id:
                return current
            next_sequence = current.record.heartbeat_sequence + 1 if sequence is None else int(sequence)
            if next_sequence == current.record.heartbeat_sequence:
                return current
            if next_sequence < current.record.heartbeat_sequence:
                raise ClaimConflict("heartbeat sequence moved backwards")
            now = self._utc_ms_clock()
            pending_effect = current.record.pending_effect
            if (pending_effect is not None and pending_effect.get("kind") == "github-timeline"
                    and (type(pending_effect.get("started_at_utc_ms")) is not int
                         or pending_effect["started_at_utc_ms"] < 1)):
                started_at = self._pending_effect_started_at(current, pending_effect)
                if started_at is not None:
                    pending_effect = {**pending_effect, "started_at_utc_ms": started_at}
            record = replace(
                current.record,
                lifecycle=ClaimLifecycle.WORKING,
                heartbeat_sequence=next_sequence,
                heartbeat_at_utc_ms=now,
                stage=stage if stage is not None else current.record.stage,
                pending_effect=pending_effect,
                operation_id=op_id,
            )
            if self._commit_one(current, record):
                self._clear_observation(resource)
                return self._snapshot_for(record)
        raise ClaimConflict("claim changed repeatedly while recording heartbeat")

    @_serialize_resources("resource")
    def park(
        self,
        resource: ResourceIdentity,
        generation: str,
        run_id: str,
        *,
        reason: str,
        wake_condition: str,
        stage: str | None = None,
        wake_updated_at_utc_ms: int | None = None,
        operation_id: str | None = None,
    ) -> ClaimSnapshot:
        if not reason.strip() or not wake_condition.strip():
            raise ValueError("park reason and wake condition are required")
        if wake_updated_at_utc_ms is not None and (
            type(wake_updated_at_utc_ms) is not int or wake_updated_at_utc_ms < 1
        ):
            raise ValueError("wake_updated_at_utc_ms must be a positive integer")
        current = self._require_owner(resource, generation, run_id)
        self._require_no_effect(current.record)
        op_id = operation_id or _new_id()
        if current.record.operation_id == op_id:
            return current
        for _ in range(self._max_state_retries):
            record = replace(
                current.record,
                lifecycle=ClaimLifecycle.WAITING,
                stage=stage if stage is not None else current.record.stage,
                park_reason=reason,
                wake_condition=wake_condition,
                wake_updated_at_utc_ms=wake_updated_at_utc_ms,
                operation_id=op_id,
            )
            if self._commit_one(current, record):
                self._clear_observation(resource)
                return self._snapshot_for(record)
            latest = self.read(resource)
            if latest is None or not _heartbeat_only_advance(current.record, latest.record):
                raise ClaimConflict("claim changed while parking")
            current = latest
        raise ClaimConflict("claim changed repeatedly while parking")

    @_serialize_resources("resource")
    def release(
        self,
        resource: ResourceIdentity,
        generation: str,
        run_id: str,
        *,
        stage: str | None = None,
        operation_id: str | None = None,
    ) -> ClaimSnapshot:
        current = self._require_owner(resource, generation, run_id)
        self._require_no_effect(current.record)
        op_id = operation_id or _new_id()
        if current.record.operation_id == op_id:
            return current
        for _ in range(self._max_state_retries):
            record = replace(
                current.record,
                lifecycle=ClaimLifecycle.RELEASED,
                stage=stage if stage is not None else current.record.stage,
                wake_condition=None,
                wake_updated_at_utc_ms=None,
                park_reason=None,
                operation_id=op_id,
            )
            if self._commit_one(current, record):
                self._clear_observation(resource)
                return self._snapshot_for(record)
            latest = self.read(resource)
            if latest is None or not _heartbeat_only_advance(current.record, latest.record):
                raise ClaimConflict("claim changed while releasing")
            current = latest
        raise ClaimConflict("claim changed repeatedly while releasing")

    def observe_staleness(self, resource: ResourceIdentity) -> StaleObservation | None:
        """Observe an unchanged active claim using this observer's monotonic clock."""
        transaction = getattr(self._observation_store, "observation_transaction", nullcontext)
        for _ in range(3):
            with self._lock:
                self._load_observations()
                epoch = self._observation_epoch
                prior = self._observations.get(resource)
            try:
                snapshot = self.read(resource)
            except Exception:
                self._clear_observation(resource)
                raise
            with self._lock, transaction():
                self._load_observations()
                current = self._observations.get(resource)
                # Keep this read across unrelated changes if the same clock survived.
                if self._observation_epoch != epoch and (
                    prior is None or current is None or prior.observation_token != current.observation_token
                ):
                    continue
                return self._record_observation(resource, snapshot)
        return None

    def _record_observation(
        self, resource: ResourceIdentity, snapshot: ClaimSnapshot | None
    ) -> StaleObservation | None:
        now = self._monotonic()
        if snapshot is None or snapshot.record.lifecycle not in (
            ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING, ClaimLifecycle.STALE,
        ) or snapshot.record.pending_effect is not None:
            self._interrupt_observations(resource)
            return None
        old = self._observations.get(resource)
        if (
            old is not None
            and old.oid == snapshot.oid
            and old.generation == snapshot.record.generation
            and old.heartbeat_sequence == snapshot.record.heartbeat_sequence
            and 0 <= now - old.last_observed_monotonic <= self._max_observation_gap
            and now >= old.observed_since_monotonic
        ):
            continued = replace(old, last_observed_monotonic=now)
            self._observations[resource] = continued
            self._persist_observations()
            return continued
        # A new period must fence writers in older CLI processes.  They
        # may still have this resource's previous clock in memory.
        self._interrupt_observations(resource)
        required = self.heartbeat_interval_seconds * self.missed_heartbeat_count
        observation = StaleObservation(
            resource=resource,
            oid=snapshot.oid,
            generation=snapshot.record.generation,
            heartbeat_sequence=snapshot.record.heartbeat_sequence,
            observed_since_monotonic=now,
            last_observed_monotonic=now,
            ready_at_monotonic=now + required,
            observation_token=_new_id(),
            takeover_operation_id=_new_id(),
            takeover_generation=_new_id(),
        )
        self._observations[resource] = observation
        self._persist_observations()
        return observation

    def interrupt_observations(self, resource: ResourceIdentity | None = None) -> None:
        """Forget stale-claim continuity after the observer cannot confirm remote state.

        A failed registry read can happen before candidate claim reads begin, so
        callers need a way to invalidate all observations for this observer.
        Candidate-specific failures can pass their resource to limit the reset.
        """
        if resource is not None and not isinstance(resource, ResourceIdentity):
            raise TypeError("stale observation interruption requires a ResourceIdentity")
        transaction = getattr(self._observation_store, "observation_transaction", nullcontext)
        with self._lock, transaction():
            self._interrupt_observations(resource)

    def _interrupt_observations(self, resource: ResourceIdentity | None) -> None:
        store = self._observation_store
        interrupt = getattr(store, "interrupt_observer_observations", None)
        if callable(interrupt):
            epoch, epoch_changed = interrupt(
                self._observer_id,
                None if resource is None else self._resource_key(resource),
                expected_epoch=self._observation_epoch,
            )
            self._observation_epoch = epoch
            if resource is None or epoch_changed:
                # Do not adopt an epoch advanced by another process while
                # keeping this process's older resource clocks in memory.
                self._observations.clear()
            else:
                self._observations.pop(resource, None)
        else:
            if store is None:
                self._observation_epoch += 1
            if resource is None:
                self._observations.clear()
            else:
                self._observations.pop(resource, None)
            self._persist_observations()

    @_serialize_resources("resource")
    def takeover(
        self,
        resource: ResourceIdentity,
        observation: StaleObservation,
        environment_id: str,
        run_id: str,
        *,
        claim_id_utc_ms: int | None = None,
    ) -> ClaimSnapshot:
        _validate_identity_text(environment_id, "environment_id")
        _validate_identity_text(run_id, "run_id")
        if observation.resource != resource:
            raise ClaimConflict("stale observation belongs to a different resource")
        with self._lock:
            self._assert_observation_current(observation)
            known = self._observations.get(resource)
            if known is None or known.observation_token != observation.observation_token:
                raise ClaimConflict("stale observation is unknown or was reset")
            now = self._monotonic()
            if (
                now < known.last_observed_monotonic
                or now - known.last_observed_monotonic > self._max_observation_gap
            ):
                self._clear_observation(resource)
                raise ClaimConflict("stale observation exceeded its bounded continuity gap")
        if self._monotonic() < observation.ready_at_monotonic:
            raise ClaimConflict("conservative stale observation interval has not elapsed")
        current = self.read(resource)
        if current is None or current.oid != observation.oid:
            self._clear_observation(resource)
            if current and current.record.operation_id == observation.takeover_operation_id:
                if current.record.generation != observation.takeover_generation or current.record.run_id != run_id:
                    raise ClaimConflict("takeover operation ID was reused")
                return current
            raise ClaimConflict("claim changed during stale observation")
        if current.record.generation != observation.generation:
            raise ClaimConflict("observed generation no longer owns the resource")
        self._require_no_effect(current.record)
        if current.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING, ClaimLifecycle.STALE):
            raise ClaimConflict(f"cannot take over {current.record.lifecycle.value} claim")
        now = self._utc_ms_clock()
        record = replace(
            current.record,
            generation=observation.takeover_generation,
            run_id=run_id,
            environment_id=environment_id,
            claim_id_utc_ms=now if claim_id_utc_ms is None else int(claim_id_utc_ms),
            lifecycle=ClaimLifecycle.CLAIMED,
            heartbeat_sequence=0,
            heartbeat_at_utc_ms=now,
            pending_effect=None,
            operation_id=observation.takeover_operation_id,
        )
        if not self._commit_one(current, record):
            latest = self.read(resource)
            self._clear_observation(resource)
            if latest and latest.record.operation_id == observation.takeover_operation_id:
                return latest
            raise ClaimConflict("a heartbeat or competing takeover won the race")
        self._clear_observation(resource)
        return self._snapshot_for(record)

    @_serialize_resources("snapshot")
    def begin_effect(
        self,
        snapshot: ClaimSnapshot,
        operation_id: str,
        kind: str,
        details: Mapping[str, Any],
    ) -> EffectStatus:
        """Persist one publisher effect intent before dispatching its API call."""
        _validate_identity_text(operation_id, "operation_id")
        _validate_identity_text(kind, "effect kind")
        safe_details = _json_safe(dict(details), name="effect details")
        for _ in range(self._max_state_retries):
            current = self._require_owner(snapshot.record.resource, snapshot.record.generation, snapshot.record.run_id)
            if operation_id in current.record.effect_results:
                return EffectStatus(operation_id, pending=False, completed=True,
                                    started=False, result=current.record.effect_results[operation_id])
            pending = current.record.pending_effect
            if pending is not None:
                if pending.get("operation_id") != operation_id:
                    raise PendingEffect(f"effect {pending.get('operation_id')} is still unresolved")
                if pending.get("kind") == "github-timeline" and pending.get("batch") is not None:
                    raise PendingEffect("batch timeline effect must be reconciled as a whole")
                old_details = pending.get("details")
                details_match = old_details == safe_details
                if (kind == "github-timeline" and pending.get("kind") == kind
                        and isinstance(old_details, dict) and isinstance(safe_details.get("body"), str)):
                    details_match = details_match or old_details == {
                        key: value for key, value in safe_details.items() if key != "body"
                    }
                if pending.get("kind") != kind or not details_match:
                    raise ClaimConflict("operation ID was reused with different effect details")
                if kind == "github-timeline":
                    started_at = self._pending_effect_started_at(current, pending)
                    if (old_details != safe_details or type(pending.get("started_at_utc_ms")) is not int
                            or pending["started_at_utc_ms"] < 1):
                        normalized = {
                            **pending,
                            "details": safe_details,
                            "started_at_utc_ms": started_at or self._utc_ms_clock(),
                        }
                        if not self._commit_one(current, replace(current.record, pending_effect=normalized)):
                            continue
                return EffectStatus(operation_id, pending=True, completed=False, started=False)
            record = replace(
                current.record,
                pending_effect={"operation_id": operation_id, "kind": kind, "details": safe_details,
                                "started_at_utc_ms": self._utc_ms_clock()},
                operation_id=operation_id,
            )
            if self._commit_one(current, record):
                return EffectStatus(operation_id, pending=True, completed=False, started=True)
        raise ClaimConflict("claim changed repeatedly while beginning effect")

    def _pending_effect_started_at(self, snapshot: ClaimSnapshot, pending: Mapping[str, Any]) -> int | None:
        started_at = pending.get("started_at_utc_ms")
        if type(started_at) is int and started_at > 0:
            return started_at
        history_start = getattr(self.store, "pending_effect_started_at_utc_ms", None)
        operation_id = pending.get("operation_id")
        if callable(history_start) and isinstance(operation_id, str):
            started_at = history_start(snapshot.oid, operation_id)
            if type(started_at) is int and started_at > 0:
                return started_at
        commit_time = getattr(self.store, "commit_time_utc_ms", None)
        return commit_time(snapshot.oid) if callable(commit_time) else None

    @_serialize_resources("snapshot")
    def expire_pending_timeline_effect(
        self, snapshot: ClaimSnapshot, operation_id: str, max_age_ms: int
    ) -> bool:
        if type(max_age_ms) is not int or max_age_ms < 1:
            raise ValueError("timeline effect age limit must be a positive integer")
        current = self._require_owner(snapshot.record.resource, snapshot.record.generation, snapshot.record.run_id)
        pending = current.record.pending_effect
        if pending is None or pending.get("operation_id") != operation_id:
            return False
        if pending.get("kind") != "github-timeline":
            return False
        started_at = self._pending_effect_started_at(current, pending)
        now = self._utc_ms_clock()
        if started_at is None or now < started_at:
            return False
        # Let recovery resume after the limit but retain the marker and body so a later post can be confirmed.
        return now - started_at >= max_age_ms

    @_serialize_resources("snapshot")
    def retry_pending_timeline_effect(
        self, snapshot: ClaimSnapshot, operation_id: str, max_age_ms: int
    ) -> bool:
        if type(max_age_ms) is not int or max_age_ms < 1:
            raise ValueError("timeline effect age limit must be a positive integer")
        for _ in range(self._max_state_retries):
            current = self._require_owner(snapshot.record.resource, snapshot.record.generation, snapshot.record.run_id)
            pending = current.record.pending_effect
            if pending is None or pending.get("operation_id") != operation_id:
                return False
            if pending.get("kind") != "github-timeline":
                return False
            started_at = self._pending_effect_started_at(current, pending)
            now = self._utc_ms_clock()
            if started_at is None or now < started_at or now - started_at < max_age_ms:
                return False
            retried = {**pending, "started_at_utc_ms": now, "retry_id": _new_id()}
            if self._commit_one(current, replace(current.record, pending_effect=retried)):
                return True
        raise ClaimConflict("claim changed repeatedly while retrying a timeline effect")

    @_serialize_resources("snapshot")
    def finish_effect(
        self,
        snapshot: ClaimSnapshot,
        operation_id: str,
        result: Any,
    ) -> EffectStatus:
        """Record a reconciled effect outcome; retries return the stored result."""
        safe_result = _json_safe(result, name="effect result")
        for _ in range(self._max_state_retries):
            current = self._require_owner(snapshot.record.resource, snapshot.record.generation, snapshot.record.run_id)
            if operation_id in current.record.effect_results:
                return EffectStatus(operation_id, pending=False, completed=True,
                                    started=False, result=current.record.effect_results[operation_id])
            pending = current.record.pending_effect
            if pending is None or pending.get("operation_id") != operation_id:
                raise ClaimConflict("effect is not the current pending operation")
            effects = dict(current.record.effect_results)
            effects[operation_id] = safe_result
            record = replace(
                current.record,
                pending_effect=None,
                effect_results=effects,
                operation_id=f"{operation_id}:complete",
            )
            if self._commit_one(current, record):
                return EffectStatus(operation_id, pending=False, completed=True,
                                    started=False, result=safe_result)
        raise ClaimConflict("claim changed repeatedly while finishing effect")

    @_serialize_resources("snapshot")
    def drop_effect(self, snapshot: ClaimSnapshot, operation_id: str, *, unchanged: bool = False) -> bool:
        """Forget a write the provider does not have. ``unchanged``: only while the claim is still exactly ``snapshot``."""
        for _ in range(self._max_state_retries):
            current = self._require_owner(snapshot.record.resource, snapshot.record.generation, snapshot.record.run_id)
            pending = current.record.pending_effect
            if (pending is None or pending.get("operation_id") != operation_id
                    or (unchanged and current.oid != snapshot.oid)):
                return False
            if self._commit_one(current, replace(current.record, pending_effect=None,
                                                 operation_id=f"{operation_id}:dropped")):
                return True
        raise ClaimConflict("claim changed repeatedly while dropping effect")

    @_serialize_resources("resource")
    def guarded_update_refs(
        self,
        resource: ResourceIdentity,
        generation: str,
        run_id: str,
        updates: Mapping[str, tuple[str | None, str | None]],
        *,
        operation_id: str | None = None,
        checkpoint_ref: str | None = None,
        checkpoint_oid: str | None = None,
    ) -> ClaimSnapshot | bool:
        """Fence branch/checkpoint ref updates with a fresh state-ref advance.

        The data commits are uploaded by the same atomic push as their target
        refs.  The claim ref is advanced to a fresh unique state commit in the
        same transaction; no untested same-OID assertion is used.
        """
        if resource.ref in updates:
            raise ValueError("the claim ref is managed by SharedAuthority")
        if checkpoint_ref is not None:
            if checkpoint_oid is None:
                raise ValueError("checkpoint_oid is required with checkpoint_ref")
            if checkpoint_ref not in updates or updates[checkpoint_ref][1] != checkpoint_oid:
                raise ValueError("checkpoint ref and oid must appear in the guarded updates")
        op_id = operation_id or _new_id()
        for _ in range(self._max_state_retries):
            current = self._require_owner(resource, generation, run_id)
            self._require_no_effect(current.record)
            for ref in updates:
                self._validate_guarded_target(resource, current.record, ref)
            if current.record.operation_id == op_id:
                if all(self.store.read_ref(ref) == new for ref, (_, new) in updates.items()):
                    return current
                raise UnknownRefOutcome("operation ID is current but target refs do not match")
            record = replace(
                current.record,
                checkpoint_ref=checkpoint_ref or current.record.checkpoint_ref,
                checkpoint_oid=checkpoint_oid or current.record.checkpoint_oid,
                checkpoint_operation_id=op_id if checkpoint_ref else current.record.checkpoint_operation_id,
                operation_id=op_id,
            )
            new_state_oid = self.store.write_record(record, current.oid)
            transaction = dict(updates)
            transaction[resource.ref] = (current.oid, new_state_oid)
            allowed = [current.record.owned_branch_ref] if current.record.owned_branch_ref else []
            evidence_ref = screenshot_ref_for(resource, generation) if resource.kind == ResourceKind.PR else None
            if evidence_ref is not None and evidence_ref in updates:
                allowed.append(evidence_ref)
            allowed_refs = tuple(allowed)
            if self.store.compare_and_swap(transaction, allowed_refs=allowed_refs):
                return ClaimSnapshot(record, new_state_oid, resource.ref)
            latest = self.read(resource)
            if latest is None or latest.record.generation != generation or latest.record.run_id != run_id:
                raise LostOwnership("claim ownership changed during guarded ref update")
            # A target branch/checkpoint changed independently; do not retry a
            # caller's old expected OID as though it were still current.
            if any(self.store.read_ref(ref) != expected for ref, (expected, _) in updates.items()):
                return False
        raise ClaimConflict("claim changed repeatedly during guarded ref update")

    @_serialize_resources("issue", "pull_request")
    def link_issue_to_active_pr(
        self,
        issue: ResourceIdentity,
        issue_generation: str,
        issue_run_id: str,
        pull_request: ResourceIdentity,
        *,
        pr_generation: str,
        pr_run_id: str,
        pr_expected_oid: str,
        operation_id: str,
    ) -> HandoffSnapshot:
        """Release a joining issue while preserving an already-active PR owner.

        The joining issue and PR backlink move in one exact-ref transaction.
        Heartbeat-only changes to either owned record may be retried, but an
        unexpected lifecycle, generation, effect, or relationship change is a
        conflict.  The PR is never reacquired or assigned a new generation.
        """
        if issue.kind != ResourceKind.ISSUE or pull_request.kind != ResourceKind.PR:
            raise ValueError("active-PR join must connect an issue to a pull request")
        if issue.repository != pull_request.repository:
            raise ValueError("active-PR join resources must belong to the same repository")
        _validate_identity_text(issue_generation, "issue generation")
        _validate_identity_text(issue_run_id, "issue run_id")
        _validate_identity_text(pr_generation, "PR generation")
        _validate_identity_text(pr_run_id, "PR run_id")
        _validate_identity_text(operation_id, "operation_id")
        if not _valid_oid(pr_expected_oid):
            raise ValueError("pr_expected_oid must be a full Git object ID")

        def completed(issue_state: ClaimSnapshot | None, pr_state: ClaimSnapshot | None):
            if issue_state is None or pr_state is None:
                return False
            ir, prr = issue_state.record, pr_state.record
            return bool(
                ir.generation == issue_generation
                and ir.run_id == issue_run_id
                and ir.lifecycle == ClaimLifecycle.RELEASED
                and ir.handoff_operation_id == operation_id
                and ir.handoff_resource == pull_request
                and ir.handoff_status == "complete"
                and pull_request in ir.linked_resources
                and prr.generation == pr_generation
                and prr.run_id == pr_run_id
                and prr.lifecycle in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
                and issue in prr.linked_resources
            )

        issue_state = self.read(issue)
        pr_state = self.read(pull_request)
        if completed(issue_state, pr_state):
            return HandoffSnapshot(operation_id, issue_state, pr_state)
        if issue_state is None:
            raise LostOwnership("joining issue has no current ownership record")
        if pr_state is None:
            raise LostOwnership("active PR claim is missing")
        if pr_state.oid != pr_expected_oid:
            raise ClaimConflict("active-PR join requires the exact observed PR revision")
        if (
            pr_state.record.generation != pr_generation
            or pr_state.record.run_id != pr_run_id
            or pr_state.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        ):
            raise LostOwnership("active PR generation changed before issue join")

        last_issue = issue_state
        last_pr = pr_state
        for _ in range(self._max_state_retries):
            current_issue = self.read(issue)
            current_pr = self.read(pull_request)
            if completed(current_issue, current_pr):
                return HandoffSnapshot(operation_id, current_issue, current_pr)
            if current_issue is None or current_pr is None:
                raise LostOwnership("issue or PR ownership record disappeared during join")
            if current_issue.record.generation != issue_generation or current_issue.record.run_id != issue_run_id:
                raise LostOwnership("joining issue ownership changed before active-PR join")
            if current_issue.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("joining issue is no longer actively owned")
            if current_pr.record.generation != pr_generation or current_pr.record.run_id != pr_run_id:
                raise LostOwnership("active PR generation changed during issue join")
            if current_pr.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("active PR lifecycle changed during issue join")
            if current_issue.record.pending_effect is not None or current_pr.record.pending_effect is not None:
                raise PendingEffect("pending publisher effect blocks active-PR join")
            if current_issue.oid != last_issue.oid and not _heartbeat_only_advance(last_issue.record, current_issue.record):
                raise ClaimConflict("joining issue changed beyond a heartbeat during active-PR join")
            if current_pr.oid != last_pr.oid and not _heartbeat_only_advance(last_pr.record, current_pr.record):
                raise ClaimConflict("active PR changed beyond a heartbeat during issue join")

            issue_record = current_issue.record
            pr_record = current_pr.record
            if issue_record.handoff_operation_id == operation_id and issue_record.handoff_status == "pending":
                raise PendingEffect("issue has an unresolved handoff operation")
            if issue_record.handoff_resource not in (None, pull_request):
                raise ClaimConflict("joining issue is already associated with a different resource")
            other_prs = tuple(
                linked for linked in issue_record.linked_resources
                if linked.kind == ResourceKind.PR and linked != pull_request
            )
            if other_prs:
                raise ClaimConflict("joining issue is already linked to another pull request")
            if pr_record.handoff_operation_id and pr_record.handoff_status == "pending":
                raise PendingEffect("active PR has an unresolved handoff operation")

            new_issue_record = replace(
                issue_record,
                lifecycle=ClaimLifecycle.RELEASED,
                handoff_operation_id=operation_id,
                handoff_resource=pull_request,
                handoff_status="complete",
                linked_resources=(pull_request,),
                wake_condition=None,
                park_reason=None,
                operation_id=f"{operation_id}:issue-linked",
            )
            pr_links = tuple(dict.fromkeys((*pr_record.linked_resources, issue)))
            new_pr_record = replace(
                pr_record,
                linked_resources=pr_links,
                operation_id=f"{operation_id}:pr-linked",
            )
            issue_oid = self.store.write_record(new_issue_record, current_issue.oid)
            pr_oid = self.store.write_record(new_pr_record, current_pr.oid)
            if self.store.compare_and_swap({
                issue.ref: (current_issue.oid, issue_oid),
                pull_request.ref: (current_pr.oid, pr_oid),
            }):
                return HandoffSnapshot(
                    operation_id,
                    ClaimSnapshot(new_issue_record, issue_oid, issue.ref),
                    ClaimSnapshot(new_pr_record, pr_oid, pull_request.ref),
                )

            latest_issue = self.read(issue)
            latest_pr = self.read(pull_request)
            if completed(latest_issue, latest_pr):
                return HandoffSnapshot(operation_id, latest_issue, latest_pr)
            if latest_issue is None or latest_pr is None:
                raise ClaimConflict("issue or PR ref changed during active-PR join")
            if latest_issue.record.generation != issue_generation or latest_issue.record.run_id != issue_run_id:
                raise LostOwnership("joining issue owner changed during active-PR join")
            if latest_pr.record.generation != pr_generation or latest_pr.record.run_id != pr_run_id:
                raise LostOwnership("active PR generation changed during issue join")
            if latest_issue.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("joining issue lifecycle changed during active-PR join")
            if latest_pr.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("active PR lifecycle changed during issue join")
            if not _unchanged_or_heartbeat_advance(current_issue.record, latest_issue.record):
                raise ClaimConflict("joining issue changed during active-PR join")
            if not _unchanged_or_heartbeat_advance(current_pr.record, latest_pr.record):
                raise ClaimConflict("active PR changed during active-PR join")
            last_issue, last_pr = latest_issue, latest_pr
        raise ClaimConflict("owned records changed repeatedly while linking issue to active PR")

    @_serialize_resources("issue", "pull_request", "linked_issues")
    def begin_handoff(
        self,
        issue: ResourceIdentity,
        issue_generation: str,
        issue_run_id: str,
        pull_request: ResourceIdentity,
        *,
        branch: str,
        operation_id: str | None = None,
        pr_expected_oid: str | None = None,
        allow_released_pr: bool = False,
        linked_issues: tuple[ResourceIdentity, ...] | list[ResourceIdentity] = (),
    ) -> HandoffSnapshot:
        """Atomically claim a new PR and link the primary/eligible related issues.

        Related issues with absent refs get a dormant RELEASED link record;
        existing released records gain a reciprocal backlink. Live, waiting,
        stale, transferring, or effect-pending secondary records are not
        changed and are listed in ``HandoffSnapshot.skipped_resources``.
        """
        if issue.kind != ResourceKind.ISSUE or pull_request.kind != ResourceKind.PR:
            raise ValueError("handoff must connect an issue resource to a pull request resource")
        if issue.repository != pull_request.repository:
            raise ValueError("handoff resources must belong to the same repository")
        if not branch:
            raise ValueError("handoff branch is required")
        owned_branch_ref = _owned_branch_ref(branch, self.default_branch)
        op_id = operation_id or _new_id()
        _validate_identity_text(op_id, "operation_id")
        normalized_related: list[ResourceIdentity] = []
        for related in linked_issues:
            if not isinstance(related, ResourceIdentity):
                raise TypeError("linked_issues must contain ResourceIdentity values")
            if related.kind != ResourceKind.ISSUE or related.repository != issue.repository:
                raise ValueError("linked issues must be issue resources in the same repository")
            if related == issue:
                continue
            if related not in normalized_related:
                normalized_related.append(related)
        normalized_related.sort(key=lambda item: item.number or 0)
        current_issue = self._require_owner(issue, issue_generation, issue_run_id)
        if current_issue.record.pending_effect is not None:
            raise PendingEffect("pending publisher effect blocks issue-to-PR handoff")
        existing_pr = self.read(pull_request)
        if (
            current_issue.record.handoff_operation_id == op_id
            and current_issue.record.handoff_resource == pull_request
            and existing_pr
            and existing_pr.record.handoff_operation_id == op_id
        ):
            skipped = tuple(
                related for related in normalized_related
                if related not in existing_pr.record.linked_resources
            )
            return HandoffSnapshot(op_id, current_issue, existing_pr, skipped)
        if current_issue.record.handoff_operation_id and current_issue.record.handoff_status == "pending":
            raise ClaimConflict("issue already has a pending handoff")
        if existing_pr:
            if existing_pr.record.pending_effect is not None:
                raise PendingEffect("pending PR publisher effect blocks handoff")
            if existing_pr.oid != pr_expected_oid:
                raise ClaimConflict("PR handoff requires its exact observed revision")
            if existing_pr.record.lifecycle != ClaimLifecycle.RELEASED or not allow_released_pr:
                raise ClaimConflict("pull request is already claimed or not eligible for reacquisition")
        elif pr_expected_oid is not None:
            raise ClaimConflict("expected PR revision exists but its ref is absent")

        generation = _new_id()
        now = self._utc_ms_clock()
        secondary_updates: dict[str, tuple[str | None, str | None]] = {}
        skipped_resources: list[ResourceIdentity] = []
        accepted_related: list[ResourceIdentity] = []
        for related in normalized_related:
            secondary = self.read(related)
            if secondary is None:
                linked_record = ClaimRecord(
                    resource=related,
                    claim_id_utc_ms=now,
                    generation=_new_id(),
                    run_id=op_id,
                    environment_id=current_issue.record.environment_id,
                    lifecycle=ClaimLifecycle.RELEASED,
                    heartbeat_at_utc_ms=now,
                    handoff_operation_id=op_id,
                    handoff_resource=pull_request,
                    handoff_status="complete",
                    linked_resources=(pull_request,),
                    operation_id=f"{op_id}:linked-issue-{related.number}",
                )
                secondary_updates[related.ref] = (None, self.store.write_record(linked_record))
                accepted_related.append(related)
                continue
            record = secondary.record
            if (
                record.lifecycle != ClaimLifecycle.RELEASED
                or record.pending_effect is not None
                or record.handoff_status == "pending"
                or record.handoff_resource not in (None, pull_request)
                or any(
                    linked.kind == ResourceKind.PR and linked != pull_request
                    for linked in record.linked_resources
                )
            ):
                # In particular, never replace or release a live secondary
                # issue owner while the primary issue is handing off.
                skipped_resources.append(related)
                continue
            links = tuple(dict.fromkeys((*record.linked_resources, pull_request)))
            linked_record = replace(
                record,
                handoff_operation_id=record.handoff_operation_id or op_id,
                handoff_resource=record.handoff_resource or pull_request,
                handoff_status=record.handoff_status or "complete",
                linked_resources=links,
                operation_id=f"{op_id}:linked-issue-{related.number}",
            )
            secondary_updates[related.ref] = (secondary.oid, self.store.write_record(linked_record, secondary.oid))
            accepted_related.append(related)

        previous_links = existing_pr.record.linked_resources if existing_pr else ()
        pr_links = tuple(dict.fromkeys((issue, *previous_links, *accepted_related)))
        pr_record = ClaimRecord(
            resource=pull_request,
            claim_id_utc_ms=now,
            generation=generation,
            run_id=issue_run_id,
            environment_id=current_issue.record.environment_id,
            lifecycle=ClaimLifecycle.CLAIMED,
            heartbeat_at_utc_ms=now,
            handoff_operation_id=op_id,
            handoff_resource=issue,
            handoff_branch=branch,
            handoff_status="pending",
            linked_resources=pr_links,
            owned_branch_ref=owned_branch_ref,
            operation_id=f"{op_id}:pr-intent",
        )
        pr_oid = self.store.write_record(pr_record, existing_pr.oid if existing_pr else None)
        for _ in range(self._max_state_retries):
            issue_record = replace(
                current_issue.record,
                handoff_operation_id=op_id,
                handoff_resource=pull_request,
                handoff_branch=branch,
                handoff_status="pending",
                operation_id=f"{op_id}:issue-intent",
            )
            issue_oid = self.store.write_record(issue_record, current_issue.oid)
            updates = {
                issue.ref: (current_issue.oid, issue_oid),
                pull_request.ref: (existing_pr.oid if existing_pr else None, pr_oid),
                **secondary_updates,
            }
            if self.store.compare_and_swap(updates):
                return HandoffSnapshot(
                    op_id,
                    ClaimSnapshot(issue_record, issue_oid, issue.ref),
                    ClaimSnapshot(pr_record, pr_oid, pull_request.ref),
                    tuple(skipped_resources),
                )

            latest_issue, latest_pr = self.read(issue), self.read(pull_request)
            if (
                latest_issue and latest_pr
                and latest_issue.record.generation == issue_generation
                and latest_issue.record.run_id == issue_run_id
                and latest_issue.record.handoff_operation_id == op_id
                and latest_issue.record.handoff_resource == pull_request
                and latest_issue.record.handoff_branch == branch
                and latest_issue.record.handoff_status == "pending"
                and latest_pr.record.generation == generation
                and latest_pr.record.run_id == issue_run_id
                and latest_pr.record.handoff_operation_id == op_id
                and latest_pr.record.handoff_resource == issue
                and latest_pr.record.handoff_branch == branch
                and latest_pr.record.handoff_status == "pending"
            ):
                return HandoffSnapshot(op_id, latest_issue, latest_pr, tuple(skipped_resources))
            if latest_issue is None or latest_issue.record.generation != issue_generation \
                    or latest_issue.record.run_id != issue_run_id:
                raise LostOwnership("issue ownership changed during issue-to-PR handoff")
            if latest_issue.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("issue lifecycle changed during issue-to-PR handoff")
            self._require_no_effect(latest_issue.record)

            expected_pr_oid = existing_pr.oid if existing_pr else None
            if (latest_pr.oid if latest_pr else None) != expected_pr_oid:
                raise ClaimConflict("pull-request ref changed during issue-to-PR handoff")
            if any(self.store.read_ref(ref) != expected for ref, (expected, _) in secondary_updates.items()):
                raise ClaimConflict("related issue ref changed during issue-to-PR handoff")
            if latest_issue.oid == current_issue.oid or not _heartbeat_only_advance(
                current_issue.record, latest_issue.record
            ):
                raise ClaimConflict("issue-to-PR handoff lost a conditional ref race")
            current_issue = latest_issue

        raise ClaimConflict("issue changed repeatedly during issue-to-PR handoff")

    @_serialize_resources("issue", "pull_request")
    def complete_handoff(
        self,
        issue: ResourceIdentity,
        issue_generation: str,
        issue_run_id: str,
        pull_request: ResourceIdentity,
        pr_generation: str,
        *,
        operation_id: str,
    ) -> HandoffSnapshot:
        """Release the issue only while the pending, verified PR generation matches."""
        def completed(issue_state, pr_state) -> bool:
            return bool(
                issue_state and pr_state
                and issue_state.record.generation == issue_generation
                and issue_state.record.run_id == issue_run_id
                and issue_state.record.lifecycle == ClaimLifecycle.RELEASED
                and issue_state.record.handoff_operation_id == operation_id
                and issue_state.record.handoff_resource == pull_request
                and issue_state.record.handoff_status == "complete"
                and pull_request in issue_state.record.linked_resources
                and pr_state.record.generation == pr_generation
                and pr_state.record.run_id == issue_run_id
                and pr_state.record.lifecycle in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
                and pr_state.record.handoff_operation_id == operation_id
                and pr_state.record.handoff_resource == issue
                and pr_state.record.handoff_status == "complete"
                and issue in pr_state.record.linked_resources
            )

        issue_snapshot = self.read(issue)
        pr_snapshot = self.read(pull_request)
        if completed(issue_snapshot, pr_snapshot):
            return HandoffSnapshot(operation_id, issue_snapshot, pr_snapshot)
        if issue_snapshot is None or pr_snapshot is None:
            raise ClaimConflict("handoff claim refs are missing")
        if (
            issue_snapshot.record.generation != issue_generation
            or issue_snapshot.record.run_id != issue_run_id
            or issue_snapshot.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        ):
            raise LostOwnership("issue ownership changed before handoff completion")
        if (
            pr_snapshot.record.generation != pr_generation
            or pr_snapshot.record.run_id != issue_run_id
            or pr_snapshot.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        ):
            raise LostOwnership("PR generation changed before handoff completion")
        if issue_snapshot.record.handoff_operation_id != operation_id \
                or issue_snapshot.record.handoff_status != "pending":
            raise ClaimConflict("issue has no matching pending handoff")
        if pr_snapshot.record.handoff_operation_id != operation_id \
                or pr_snapshot.record.handoff_resource != issue \
                or pr_snapshot.record.handoff_status != "pending":
            raise ClaimConflict("PR generation does not match the pending issue handoff")
        self._require_no_effect(issue_snapshot.record)
        self._require_no_effect(pr_snapshot.record)

        for _ in range(self._max_state_retries):
            issue_record = replace(
                issue_snapshot.record,
                lifecycle=ClaimLifecycle.RELEASED,
                handoff_status="complete",
                linked_resources=(pull_request,),
                operation_id=f"{operation_id}:issue-complete",
            )
            pr_record = replace(
                pr_snapshot.record,
                lifecycle=ClaimLifecycle.WORKING,
                handoff_status="complete",
                operation_id=f"{operation_id}:pr-complete",
            )
            issue_oid = self.store.write_record(issue_record, issue_snapshot.oid)
            pr_oid = self.store.write_record(pr_record, pr_snapshot.oid)
            allowed_refs = tuple(
                ref for ref in (issue_snapshot.record.owned_branch_ref, pr_snapshot.record.owned_branch_ref) if ref
            )
            if self.store.compare_and_swap({
                issue.ref: (issue_snapshot.oid, issue_oid),
                pull_request.ref: (pr_snapshot.oid, pr_oid),
            }, allowed_refs=allowed_refs):
                return HandoffSnapshot(
                    operation_id,
                    ClaimSnapshot(issue_record, issue_oid, issue.ref),
                    ClaimSnapshot(pr_record, pr_oid, pull_request.ref),
                )

            latest_issue, latest_pr = self.read(issue), self.read(pull_request)
            if completed(latest_issue, latest_pr):
                return HandoffSnapshot(operation_id, latest_issue, latest_pr)
            if latest_issue is None or latest_pr is None:
                raise ClaimConflict("handoff claim refs changed before issue release")
            if latest_issue.record.generation != issue_generation \
                    or latest_issue.record.run_id != issue_run_id:
                raise LostOwnership("issue ownership changed before handoff completion")
            if latest_pr.record.generation != pr_generation or latest_pr.record.run_id != issue_run_id:
                raise LostOwnership("PR generation changed before handoff completion")
            if latest_issue.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("issue lifecycle changed before handoff completion")
            if latest_pr.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING):
                raise LostOwnership("PR lifecycle changed before handoff completion")
            if latest_issue.record.handoff_operation_id != operation_id \
                    or latest_issue.record.handoff_status != "pending":
                raise ClaimConflict("issue handoff changed before issue release")
            if latest_pr.record.handoff_operation_id != operation_id \
                    or latest_pr.record.handoff_resource != issue \
                    or latest_pr.record.handoff_status != "pending":
                raise ClaimConflict("PR handoff changed before issue release")
            self._require_no_effect(latest_issue.record)
            self._require_no_effect(latest_pr.record)
            if not _unchanged_or_heartbeat_advance(issue_snapshot.record, latest_issue.record):
                raise ClaimConflict("issue changed beyond a heartbeat before issue release")
            if not _unchanged_or_heartbeat_advance(pr_snapshot.record, latest_pr.record):
                raise ClaimConflict("PR changed beyond a heartbeat before issue release")
            if latest_issue.oid == issue_snapshot.oid and latest_pr.oid == pr_snapshot.oid:
                raise ClaimConflict("ownership changed before issue release")
            issue_snapshot, pr_snapshot = latest_issue, latest_pr

        raise ClaimConflict("handoff records changed repeatedly before issue release")

    def _require_owner(
        self, resource: ResourceIdentity, generation: str, run_id: str
    ) -> ClaimSnapshot:
        current = self.read(resource)
        if (
            current is None
            or current.record.generation != generation
            or current.record.run_id != run_id
            or current.record.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        ):
            raise LostOwnership(f"generation {generation} no longer owns {resource.ref}")
        return current

    @staticmethod
    def _require_no_effect(record: ClaimRecord) -> None:
        if record.pending_effect is not None:
            raise PendingEffect(
                f"publisher operation {record.pending_effect.get('operation_id')} is unresolved"
            )

    def _commit_one(self, current: ClaimSnapshot, record: ClaimRecord) -> bool:
        oid = self.store.write_record(record, current.oid)
        return self.store.compare_and_swap({current.ref: (current.oid, oid)})

    def _snapshot_for(self, record: ClaimRecord) -> ClaimSnapshot:
        # Read back to account for an acknowledged write followed by an
        # immediate concurrent heartbeat. A returned snapshot is always the
        # authoritative current revision, not a local prediction.
        current = self.read(record.resource)
        if current is None or current.record.generation != record.generation:
            raise LostOwnership("claim changed immediately after transition")
        return current

    def _validate_guarded_target(
        self, resource: ResourceIdentity, record: ClaimRecord, ref: str
    ) -> None:
        if ref.startswith(f"{CLAIM_REF_PREFIX}/"):
            raise ValueError("guarded data updates cannot write claim or registry refs")
        staging_prefix = getattr(self.store, "staging_prefix", "refs/heads/pr-chain-staging/")
        if ref.startswith(staging_prefix):
            if resource.number is None:
                raise ValueError("repository claims cannot publish per-resource staging refs")
            expected = checkpoint_ref_for(resource, record.generation, record.run_id)
            if ref == expected:
                return
            raise ValueError("staging refs must be scoped to this resource and ownership generation")
        if ref.startswith("refs/heads/pr-chain-evidence/"):
            if ref == screenshot_ref_for(resource, record.generation):
                return
            raise ValueError("screenshot evidence ref must match this PR and ownership generation")
        if record.owned_branch_ref and ref == record.owned_branch_ref:
            return
        raise ValueError(f"ref is not a checkpoint, generation staging ref, or owned branch: {ref}")

    @staticmethod
    def _resource_key(resource: ResourceIdentity) -> str:
        return json.dumps(resource.to_dict(), sort_keys=True, separators=(",", ":"))

    def _load_observations(self) -> None:
        store = self._observation_store
        if store is None:
            return
        outer = store.read_observations()
        self._observation_epoch, scoped = GitPushRefStore._observer_observation_state(
            outer.get(self._observer_id, {})
        )
        now = self._monotonic()
        loaded: dict[ResourceIdentity, StaleObservation] = {}
        for key, value in scoped.items():
            if not isinstance(value, dict):
                continue
            try:
                resource = ResourceIdentity.from_dict(value["resource"])
                if key != self._resource_key(resource):
                    continue
                observed_since = float(value["observed_since_monotonic"])
                last_observed = float(value["last_observed_monotonic"])
                ready_at = float(value["ready_at_monotonic"])
                required = self.heartbeat_interval_seconds * self.missed_heartbeat_count
                if not all(math.isfinite(clock) for clock in (observed_since, last_observed, ready_at)):
                    continue
                # The writer computes this deadline with the same interval formula.
                if (
                    last_observed < observed_since
                    or ready_at <= observed_since
                    or ready_at != observed_since + required
                    or now < observed_since
                    or now < last_observed
                    or now - last_observed > self._max_observation_gap
                ):
                    continue
                loaded[resource] = StaleObservation(
                    resource=resource,
                    oid=str(value["oid"]),
                    generation=str(value["generation"]),
                    heartbeat_sequence=int(value["heartbeat_sequence"]),
                    observed_since_monotonic=observed_since,
                    last_observed_monotonic=last_observed,
                    ready_at_monotonic=ready_at,
                    observation_token=str(value["observation_token"]),
                    takeover_operation_id=str(value["takeover_operation_id"]),
                    takeover_generation=str(value["takeover_generation"]),
                )
            except (KeyError, OverflowError, TypeError, ValueError):
                continue
        self._observations = loaded

    def _persist_observations(self) -> None:
        store = self._observation_store
        if store is None:
            return
        scoped = {
            self._resource_key(resource): {
                "resource": resource.to_dict(),
                "oid": observation.oid,
                "generation": observation.generation,
                "heartbeat_sequence": observation.heartbeat_sequence,
                "observed_since_monotonic": observation.observed_since_monotonic,
                "last_observed_monotonic": observation.last_observed_monotonic,
                "ready_at_monotonic": observation.ready_at_monotonic,
                "observation_token": observation.observation_token,
                "takeover_operation_id": observation.takeover_operation_id,
                "takeover_generation": observation.takeover_generation,
            }
            for resource, observation in self._observations.items()
        }
        if hasattr(store, "update_observations"):
            update = store.update_observations
            if "expected_epoch" in signature(update).parameters:
                self._observation_epoch = update(
                    self._observer_id, scoped, expected_epoch=self._observation_epoch
                )
            else:
                update(self._observer_id, scoped)
        else:
            outer = store.read_observations()
            outer[self._observer_id] = scoped
            store.write_observations(outer)

    def _clear_observation(self, resource: ResourceIdentity) -> None:
        self.interrupt_observations(resource)

    def _assert_observation_current(self, observation: StaleObservation) -> None:
        store = self._observation_store
        if store is None:
            return
        outer = store.read_observations()
        epoch, _ = GitPushRefStore._observer_observation_state(
            outer.get(self._observer_id, {})
        )
        if epoch == self._observation_epoch:
            return
        self._load_observations()
        current = self._observations.get(observation.resource)
        if current is not None and current.observation_token == observation.observation_token:
            return
        raise ClaimConflict("stale observation continuity was interrupted in another CLI process")


def _validate_identity_text(value: str, name: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"{name} must be a non-empty, bounded identifier")


def _heartbeat_only_advance(before: ClaimRecord, after: ClaimRecord) -> bool:
    """Whether ``after`` differs solely by a normal owner heartbeat."""
    if (
        before.generation != after.generation
        or before.run_id != after.run_id
        or before.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        or after.lifecycle not in (ClaimLifecycle.CLAIMED, ClaimLifecycle.WORKING)
        or after.heartbeat_sequence <= before.heartbeat_sequence
    ):
        return False
    normalized = replace(
        after,
        lifecycle=before.lifecycle,
        heartbeat_sequence=before.heartbeat_sequence,
        heartbeat_at_utc_ms=before.heartbeat_at_utc_ms,
        stage=before.stage,
        operation_id=before.operation_id,
    )
    return normalized == before


def _unchanged_or_heartbeat_advance(before: ClaimRecord, after: ClaimRecord) -> bool:
    return before == after or _heartbeat_only_advance(before, after)


def _validate_json_filename(filename: str) -> None:
    if (
        not isinstance(filename, str)
        or not filename
        or filename.startswith("/")
        or "\\" in filename
        or "\x00" in filename
        or any(part in ("", ".", "..") for part in filename.split("/"))
    ):
        raise ValueError("JSON filename must be a safe repository-relative path")


def _validate_owned_branch_ref(ref: str, default_branch: str = "main") -> None:
    if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
        raise ValueError("owned PR branch must be a full refs/heads/... name")
    GitPushRefStore._check_ref(ref)
    branch = ref.removeprefix("refs/heads/")
    reserved_roots = {
        "main", "master", "trunk", "evidence", "discovery", "state", "capacity",
        "pr-chain-state", "pr-chain-staging", "pr-chain-evidence", "pr-chain-discovery",
        "pr-chain-capacity", "pr-chain-environments", "pr-chain-checkpoints",
    }
    if branch == default_branch or branch.split("/", 1)[0] in reserved_roots:
        raise ValueError("owned branch must be a non-default, non-coordination branch")


def _owned_branch_ref(branch: str, default_branch: str = "main") -> str:
    ref = branch if branch.startswith("refs/heads/") else f"refs/heads/{branch}"
    _validate_owned_branch_ref(ref, default_branch)
    return ref


def checkpoint_ref_for(resource: ResourceIdentity, generation: str, run_id: str) -> str:
    """Return the immutable attempt-scoped remote checkpoint ref for a claim."""
    if resource.number is None:
        raise ValueError("repository-scoped claims do not have checkpoint refs")
    _validate_identity_text(generation, "generation")
    _validate_identity_text(run_id, "run_id")
    return (
        f"refs/heads/pr-chain-staging/{resource.kind.value}-{resource.number}/"
        f"{generation}/{run_id}"
    )


def screenshot_ref_for(resource: ResourceIdentity, generation: str) -> str:
    """Return the PR-generation-scoped sealed screenshot evidence ref."""
    if resource.kind != ResourceKind.PR or resource.number is None:
        raise ValueError("screenshot evidence refs require a pull-request resource")
    if not isinstance(generation, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,199}", generation):
        raise ValueError("generation must be a single safe ref component")
    return f"refs/heads/pr-chain-evidence/pr-{resource.number}/{generation}"


__all__ = [
    "ClaimConflict", "ClaimLifecycle", "ClaimRecord", "ClaimSnapshot", "EffectStatus",
    "GitPushRefStore", "HandoffSnapshot", "LostOwnership", "PendingEffect", "RefStoreError",
    "ResourceIdentity", "ResourceKind", "SharedAuthority", "SharedAuthorityError",
    "StaleObservation", "UnknownRefOutcome", "checkpoint_ref_for", "screenshot_ref_for",
]
