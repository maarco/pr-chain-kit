"""Isolated Git checkpoints and the worker-supervisor liveness loop.

A checkpoint is a commit whose tree is only manifest.json, so a push of it starts no
workflow. Its first parent holds the same manifest and has no parent. Its second parent
holds the visible working tree, on top of a commit with the staged index, on top of the
worker's HEAD. So each adds only its change to the history that a secret scan reads (#1052).
Creating one never writes the worker's index or branch.
The remote authority can publish the resulting commit and claim-state update in
one fenced ref transaction.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Self

if __package__:
    from . import config
else:
    import config
SCHEMA_VERSION = 2  # 1: one commit on the worker's HEAD with the full folders staged/ and working/; still readable
DEFAULT_MAX_FILE_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 64 * 1024 * 1024
DEFAULT_EXCLUSIONS = (
    ".git/**",
    "**/.git/**",
    "**/__pycache__/**",
    "**/.pytest_cache/**",
    "**/.mypy_cache/**",
    "**/.ruff_cache/**",
    "**/node_modules/**",
    "**/.venv/**",
    "**/venv/**",
    "**/dist/**",
    "**/build/**",
    "**/coverage/**",
    "**/.coverage*",
    "**/tmp/**",
    "**/temp/**",
)

_PRIVATE_COMPONENTS = {
    ".aws",
    ".azure",
    ".docker",
    ".gnupg",
    ".kube",
    ".ssh",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "known_hosts",
}
_PRIVATE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}
# Committed templates such as .env.example; their content is still scanned for secrets (#539).
_ENV_TEMPLATE_SUFFIXES = {".example", ".sample", ".template"}
# secrets.py, credentials.ts and app/secrets/route.ts hold code; a data file such as secrets.yaml does not (#539).
_SOURCE_SUFFIXES = {
    ".c", ".cc", ".cjs", ".cpp", ".cs", ".go", ".h", ".java", ".js", ".jsx", ".kt", ".mjs", ".php", ".py", ".pyi",
    ".rb", ".rs", ".swift", ".ts", ".tsx",
}
_SOURCE_DIRECTORIES = {"secrets", "credentials"}
_SECRET_PATTERNS = (
    # The whole block, so a key body swapped under an inherited header is a new match (#517).
    re.compile(
        rb"(?s)-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
        # No END line: the rest of the file, so any change below the header is a new match (fail closed).
        rb"(?:.*?-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|.*)"
    ),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9_]{30,}\b"),
    re.compile(rb"\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(
        rb"(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\"]?[A-Za-z0-9/+=._-]{20,}"
    ),
)
_SENSITIVE_STATE_KEY = re.compile(
    r"(?:secret|password|credential|token|authorization|cookie|private.?key|api.?key|access.?key)",
    re.IGNORECASE,
)
_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class CheckpointError(RuntimeError):
    """Base error for a snapshot that cannot safely be captured or restored."""


class CheckpointPolicyError(CheckpointError):
    """The candidate contains data that violates the checkpoint policy."""


class ConcurrentWorktreeChange(CheckpointError):
    """The worktree or index changed while the isolated snapshot was made."""


class CheckpointIntegrityError(CheckpointError):
    """A remote/local checkpoint does not match its immutable manifest."""


class CheckpointConfigurationMismatch(CheckpointIntegrityError):
    """A checkpoint belongs to a controller with a different recovery policy."""


class OwnershipLost(CheckpointError):
    """A liveness callback reported that this worker no longer owns the resource."""


@dataclass(frozen=True)
class CheckpointSnapshot:
    repo: Path
    commit_oid: str
    base_oid: str
    staged_tree_oid: str
    working_tree_oid: str
    digest: str
    operation_id: str
    generation: str
    run_id: str
    manifest: Mapping[str, Any]
    exclusions: tuple[str, ...] = DEFAULT_EXCLUSIONS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES


@dataclass(frozen=True)
class RestoreResult:
    worktree: Path
    base_oid: str
    checkpoint_oid: str
    staged_tree_oid: str
    working_tree_oid: str
    manifest: Mapping[str, Any]


@dataclass(frozen=True)
class RemoteCheckpointState:
    """A freshly confirmed claim pointer and its validated remote manifest."""

    claim_snapshot: Any
    manifest: Mapping[str, Any]


@dataclass(frozen=True)
class PublicationResult:
    status: str  # confirmed, pending, or rejected
    checkpoint_oid: str
    operation_id: str
    detail: str = ""


@dataclass(frozen=True)
class SupervisorEvent:
    kind: str
    at: float
    result: str
    error: str = ""


def _git(
    repo: Path, *args: str, env: Mapping[str, str] | None = None, check: bool = True
) -> bytes:
    command_env = os.environ.copy()
    if env:
        command_env.update(env)
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        env=command_env,
    )
    if check and result.returncode:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        raise CheckpointError(
            f"git {' '.join(args[:3])} failed ({result.returncode}): {err}"
        )
    return result.stdout


def _text(data: bytes, what: str) -> str:
    try:
        return data.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise CheckpointIntegrityError(f"{what} is not UTF-8") from exc


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _repo_root(worktree: Path) -> Path:
    worktree = Path(worktree).resolve()
    root = Path(
        _text(_git(worktree, "rev-parse", "--show-toplevel"), "repository root")
    )
    return root.resolve()


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _safe_relative(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise CheckpointPolicyError(f"invalid checkpoint path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise CheckpointPolicyError(
            f"checkpoint path must be repository-relative: {value!r}"
        )
    return path.as_posix()


def _has_key_suffix(basename: str) -> bool:
    """Whether a key or keystore suffix appears anywhere in the name, as in .env.jks.example."""
    return not _PRIVATE_SUFFIXES.isdisjoint(PurePosixPath(basename.lower()).suffixes)


def _is_env_template(basename: str) -> bool:
    name = basename.lower()
    return (name.startswith(".env.") and PurePosixPath(name).suffix in _ENV_TEMPLATE_SUFFIXES
            and not _has_key_suffix(name))


def _is_source_module(basename: str) -> bool:
    name = basename.lower()
    return (PurePosixPath(name).suffix in _SOURCE_SUFFIXES and not name.startswith(".env")
            and not _has_key_suffix(name))


def _is_private_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    lower_parts = tuple(part.lower() for part in parts)
    basename = lower_parts[-1]
    joined = "/".join(lower_parts)
    if ".config/gcloud/" in f"/{joined}/":
        return True
    private_parts = _PRIVATE_COMPONENTS.intersection(lower_parts)
    if private_parts and not (private_parts <= _SOURCE_DIRECTORIES and _is_source_module(basename)):
        return True
    if (
        basename == ".env"
        or (basename.startswith(".env.") and not _is_env_template(basename))
        or basename in {".envrc", "env.secret"}
    ):
        return True
    return PurePosixPath(basename).suffix.lower() in _PRIVATE_SUFFIXES


def _excluded(path: str, patterns: Iterable[str]) -> bool:
    path = path.strip("/")
    for pattern in patterns:
        pattern = str(pattern).strip("/")
        if not pattern:
            continue
        if fnmatch.fnmatchcase(path, pattern) or fnmatch.fnmatchcase(
            path, pattern.removeprefix("**/")
        ):
            return True
    return False


def _check_symlink(path: str, target: bytes) -> None:
    try:
        value = target.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CheckpointPolicyError(f"symlink target is not UTF-8: {path}") from exc
    if not value or posixpath.isabs(value) or "\\" in value:
        raise CheckpointPolicyError(f"absolute or unsupported symlink target: {path}")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), value))
    if resolved == ".." or resolved.startswith("../"):
        raise CheckpointPolicyError(f"symlink escapes the worktree: {path}")


def _is_obvious_placeholder(match: bytes) -> bool:
    if match.startswith(b"-----BEGIN "):
        return False
    value = match
    for prefix in (b"github_pat_", b"ghp_", b"gho_", b"ghs_", b"ghu_", b"ghr_", b"AKIA"):
        if match.startswith(prefix):
            value = match[len(prefix) :]
            break
    else:
        if b"=" in match or b":" in match:
            value = re.split(rb"[:=]", match, maxsplit=1)[1].strip().strip(b"\"'")
    return len(value) >= 16 and len(set(value)) == 1


def _secret_matches(data: bytes) -> set[bytes]:
    return {
        match.group(0)
        for pattern in _SECRET_PATTERNS
        for match in pattern.finditer(data)
        if not _is_obvious_placeholder(match.group(0))
    }


def _check_content(
    path: str,
    mode: str,
    data: bytes,
    max_file_bytes: int,
    before: bytes = b"",
    before_versions: Iterable[bytes] = (),
) -> None:
    if len(data) > max_file_bytes:
        raise CheckpointPolicyError(
            f"checkpoint file exceeds {max_file_bytes} bytes: {path}"
        )
    if mode == "120000":
        _check_symlink(path, data)
        return
    if mode not in {"100644", "100755"}:
        raise CheckpointPolicyError(f"unsupported Git file mode {mode} at {path}")
    # Only newly introduced secret-like strings count. Prior tree contents are
    # matched separately so key fragments cannot be assembled across parents.
    previous_matches = _secret_matches(before)
    for previous in before_versions:
        previous_matches.update(_secret_matches(previous))
    if _secret_matches(data) - previous_matches:
        raise CheckpointPolicyError(
            f"secret-like content blocks checkpoint capture: {path}"
        )


def _tree_entries(repo: Path, tree_oid: str) -> dict[str, tuple[str, str, str]]:
    result: dict[str, tuple[str, str, str]] = {}
    raw = _git(repo, "ls-tree", "-r", "-z", tree_oid)
    for record in raw.split(b"\0"):
        if not record:
            continue
        try:
            header, raw_path = record.split(b"\t", 1)
            mode, object_type, oid = header.decode("ascii").split(" ", 2)
            path = raw_path.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise CheckpointIntegrityError(
                "unsupported path or entry in checkpoint tree"
            ) from exc
        result[path] = (mode, object_type, oid)
    return result


def _tree_root_entries(repo: Path, tree_oid: str) -> dict[str, tuple[str, str, str]]:
    result: dict[str, tuple[str, str, str]] = {}
    raw = _git(repo, "ls-tree", "-z", tree_oid)
    for record in raw.split(b"\0"):
        if not record:
            continue
        try:
            header, raw_path = record.split(b"\t", 1)
            mode, object_type, oid = header.decode("ascii").split(" ", 2)
            path = raw_path.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise CheckpointIntegrityError("unsupported artifact entry") from exc
        result[path] = (mode, object_type, oid)
    return result


def _changed_paths(
    base: Mapping[str, tuple[str, str, str]],
    tree: Mapping[str, tuple[str, str, str]],
    *,
    inherited: Mapping[str, tuple[str, str, str]] | None = None,
) -> set[str]:
    return {
        path for path in set(base) | set(tree)
        if base.get(path) != tree.get(path)
        and (inherited is None or inherited.get(path) != tree.get(path))
    }


def _check_tree(
    repo: Path,
    base_oid: str,
    tree_oid: str,
    *,
    exclusions: Iterable[str],
    max_file_bytes: int,
    count_total: list[int] | None = None,
    inherited: Mapping[str, tuple[str, str, str]] | None = None,
    content_baseline: Mapping[str, tuple[str, str, str]] | None = None,
) -> tuple[int, int]:
    base = _tree_entries(repo, base_oid)
    tree = _tree_entries(repo, tree_oid)
    changed = _changed_paths(base, tree, inherited=inherited)
    total = 0
    symlinks = 0
    for path in sorted(changed):
        _safe_relative(path)
        if _is_private_path(path):
            raise CheckpointPolicyError(
                f"private file path is present in checkpoint: {path}"
            )
        if _excluded(path, exclusions):
            raise CheckpointIntegrityError(
                f"excluded path is present in checkpoint: {path}"
            )
        entry = tree.get(path)
        if entry is None:
            continue
        mode, object_type, oid = entry
        if object_type == "commit" or mode == "160000":
            raise CheckpointPolicyError(
                f"submodule/gitlink data is not checkpointed: {path}"
            )
        if object_type != "blob":
            raise CheckpointIntegrityError(
                f"unsupported object type {object_type} at {path}"
            )
        size = int(_text(_git(repo, "cat-file", "-s", oid), "blob size"))
        if size > max_file_bytes:
            raise CheckpointPolicyError(
                f"checkpoint file exceeds {max_file_bytes} bytes: {path}"
            )
        data = _git(repo, "cat-file", "blob", oid)
        before = b""
        before_versions = []
        if _secret_matches(data):
            old = base.get(path)
            if (
                old and old[1] == "blob"
                and int(_text(_git(repo, "cat-file", "-s", old[2]), "blob size")) <= max_file_bytes
            ):
                before = _git(repo, "cat-file", "blob", old[2])
            for baseline in (inherited, content_baseline):
                old = baseline.get(path) if baseline is not None else None
                if (
                    old and old[1] == "blob"
                    and int(_text(_git(repo, "cat-file", "-s", old[2]), "blob size")) <= max_file_bytes
                ):
                    before_versions.append(_git(repo, "cat-file", "blob", old[2]))
        _check_content(path, mode, data, max_file_bytes, before, before_versions)
        total += size
        symlinks += mode == "120000"
    if count_total is not None:
        count_total[0] += total
    return total, symlinks


def _tree_inventory(
    repo: Path,
    base_oid: str,
    tree_oids: Iterable[str],
    *,
    exclusions: Iterable[str],
    max_file_bytes: int,
    max_total_bytes: int,
    inherited_oid: str | None = None,
    content_baseline_oid: str | None = None,
) -> tuple[int, int, int]:
    sizes: dict[str, int] = {}
    symlinks: set[str] = set()
    base = _tree_entries(repo, base_oid)
    inherited = _tree_entries(repo, inherited_oid) if inherited_oid is not None else None
    content_baseline = (
        _tree_entries(repo, content_baseline_oid)
        if content_baseline_oid is not None else None
    )
    for tree_oid in tree_oids:
        _check_tree(
            repo,
            base_oid,
            tree_oid,
            exclusions=exclusions,
            max_file_bytes=max_file_bytes,
            inherited=inherited,
            content_baseline=content_baseline,
        )
        tree = _tree_entries(repo, tree_oid)
        for path in _changed_paths(base, tree, inherited=inherited):
            entry = tree.get(path)
            if entry is None or entry[1] != "blob":
                continue
            mode, _, oid = entry
            size = int(_text(_git(repo, "cat-file", "-s", oid), "blob size"))
            sizes[path] = max(sizes.get(path, 0), size)
            if mode == "120000":
                symlinks.add(path)
    total_bytes = sum(sizes.values())
    if total_bytes > max_total_bytes:
        raise CheckpointPolicyError(f"checkpoint exceeds {max_total_bytes} total bytes")
    return len(sizes), total_bytes, len(symlinks)


def _fingerprint(path: Path, root: Path, max_file_bytes: int) -> tuple[Any, ...] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(path).encode("utf-8", errors="strict")
        rel = path.relative_to(root).as_posix()
        _check_symlink(rel, target)
        return ("symlink", target, info.st_ino, info.st_mtime_ns)
    if not stat.S_ISREG(info.st_mode):
        raise CheckpointPolicyError(
            f"unsupported filesystem entry: {path.relative_to(root)}"
        )
    if info.st_size > max_file_bytes:
        raise CheckpointPolicyError(
            f"checkpoint file exceeds {max_file_bytes} bytes: {path.relative_to(root)}"
        )
    digest = hashlib.sha256(path.read_bytes()).digest()
    after = path.stat()
    if (info.st_ino, info.st_size, info.st_mtime_ns) != (
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise ConcurrentWorktreeChange(
            f"file changed while reading: {path.relative_to(root)}"
        )
    return ("file", info.st_ino, info.st_size, info.st_mtime_ns, digest)


def _pathspec(path: str) -> str:
    return f":(literal){path}"


def checkpoint_ref_for(resource: Any, generation: str, run_id: str) -> str:
    """Use the authority's generation-scoped checkpoint namespace."""
    try:
        from shared_authority import checkpoint_ref_for as authority_ref
    except ImportError as exc:
        raise CheckpointError(
            "shared authority checkpoint ref policy is unavailable"
        ) from exc
    return authority_ref(resource, generation, run_id)


def cleanup_stale_checkpoints(
    authority: Any,
    resource_state: Callable[[Any], Any],
    *,
    repository: str | None = None,
    now_utc_ms: int | None = None,
    log: Callable[[str], None] | None = None,
) -> tuple[int, int | None]:
    """Remove old, inactive checkpoint refs after confirming their resource and claim state."""
    from shared_authority import CLAIM_REF_PREFIX, ResourceIdentity, ResourceKind

    if not callable(resource_state):
        raise TypeError("resource_state must be callable")
    if repository is not None and not isinstance(repository, str):
        raise TypeError("repository must be a repository slug")
    if now_utc_ms is None:
        now_utc_ms = time.time_ns() // 1_000_000
    if type(now_utc_ms) is not int or now_utc_ms < 1:
        raise ValueError("now_utc_ms must be a positive integer")
    report = log if callable(log) else lambda _message: None
    store = getattr(authority, "store", None)
    if store is None or not callable(getattr(store, "list_checkpoint_refs", None)):
        raise TypeError("authority store cannot list checkpoint refs")
    try:
        listed = store.list_checkpoint_refs()
    except Exception as exc:  # noqa: BLE001 -- an unreadable listing cannot authorize deletion
        report(
            f"shared checkpoint cleanup: removed=0 stayed=unknown "
            f"(branch listing failed: {str(exc)[:120]})"
        )
        return 0, None
    if not isinstance(listed, Mapping):
        report("shared checkpoint cleanup: removed=0 stayed=unknown (invalid branch listing)")
        return 0, None
    if not listed:
        report("shared checkpoint cleanup: removed=0 stayed=0")
        return 0, 0

    prefix = getattr(store, "staging_prefix", "refs/heads/pr-chain-staging/")
    claim_cache: dict[tuple[str, int], tuple[Any, Any] | None] = {}
    state_cache: dict[tuple[str, int], str | None] = {}
    candidates: dict[str, str] = {}
    candidate_claims: dict[str, Any] = {}
    for ref, oid in sorted(listed.items()):
        if (
            not isinstance(ref, str)
            or not ref.startswith(prefix)
            or not isinstance(oid, str)
            or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid)
        ):
            continue
        parts = ref[len(prefix):].split("/")
        if (
            len(parts) != 3
            or not _SAFE_RUN_ID.fullmatch(parts[1])
            or not _SAFE_RUN_ID.fullmatch(parts[2])
        ):
            continue
        match = re.fullmatch(r"(issue|pr)-([1-9][0-9]*)", parts[0])
        if match is None:
            continue
        try:
            kind = ResourceKind(match.group(1))
            number = int(match.group(2))
            resource = (
                ResourceIdentity(repository, kind, number)
                if repository is not None
                else None
            )
        except (TypeError, ValueError):
            continue
        key = (kind.value, number)
        if key not in claim_cache:
            try:
                if resource is None:
                    claim_ref = f"{CLAIM_REF_PREFIX}/{kind.value}-{number}"
                    claim_oid = store.read_ref(claim_ref)
                    record = store.read_record(claim_oid) if claim_oid else None
                    resource = getattr(record, "resource", None)
                    if (
                        resource is None
                        or resource.kind != kind
                        or resource.number != number
                    ):
                        claim_cache[key] = None
                    else:
                        claim_cache[key] = (resource, authority.read(resource))
                else:
                    claim_cache[key] = (resource, authority.read(resource))
            except Exception:  # noqa: BLE001 -- unreadable claims stay untouched
                claim_cache[key] = None
        claim = claim_cache[key]
        if claim is None:
            continue
        resource, snapshot = claim
        if snapshot is None:
            continue
        record = getattr(snapshot, "record", None)
        if record is None or getattr(record, "resource", None) != resource:
            continue
        lifecycle = getattr(getattr(record, "lifecycle", None), "value", getattr(record, "lifecycle", None))
        if lifecycle in {"claimed", "working", "transferring"}:
            continue
        if getattr(record, "pending_effect", None) is not None or getattr(record, "handoff_status", None) == "pending":
            continue
        timestamps = [
            value
            for value in (
                getattr(record, "claim_id_utc_ms", None),
                getattr(record, "heartbeat_at_utc_ms", None),
                getattr(record, "wake_updated_at_utc_ms", None),
            )
            if type(value) is int and value > 0
        ]
        if not timestamps or now_utc_ms - max(timestamps) <= 24 * 60 * 60 * 1000:
            continue
        if key not in state_cache:
            try:
                state = resource_state(resource)
            except Exception:  # noqa: BLE001 -- unreadable GitHub state is no evidence to delete
                state = None
            if isinstance(state, Mapping):
                state = state.get("state")
            state_cache[key] = state.upper() if isinstance(state, str) else None
        state = state_cache[key]
        if state in {"CLOSED", "MERGED"} or (
            state == "OPEN"
            and (
                getattr(record, "checkpoint_ref", None) != ref
                or getattr(record, "checkpoint_oid", None) != oid
            )
        ):
            candidates[ref] = oid
            candidate_claims[ref] = snapshot
            if len(candidates) == 50:
                break

    claim_leases: dict[str, str] = {}
    for ref in tuple(candidates):
        try:
            current = authority.read(candidate_claims[ref].record.resource)
        except Exception:  # noqa: BLE001 -- a changed or unreadable claim stays untouched
            del candidates[ref]
            continue
        if current is None or current.oid != candidate_claims[ref].oid:
            del candidates[ref]
        else:
            claim_leases[current.record.resource.ref] = current.oid

    removed = 0
    failure = None
    if candidates:
        try:
            deletion_plan = {**candidates, **claim_leases}
            deleted, failure = store.delete_checkpoint_refs(deletion_plan)
            removed = len(set(deleted) & candidates.keys())
        except Exception as exc:  # noqa: BLE001 -- a failed push leaves the pass safe to retry
            failure = str(exc)[:160]
    stayed = len(listed) - removed
    suffix = f"; delete push failed: {failure}" if failure else ""
    report(f"shared checkpoint cleanup: removed={removed} stayed={stayed}{suffix}")
    return removed, stayed


def fetch_checkpoint(
    repo: str | Path,
    checkpoint_ref: str,
    expected_oid: str,
    *,
    resource: Any,
    remote: str = "origin",
) -> str:
    """Fetch a confirmed checkpoint ref into an internal ref and verify its exact SHA.

    This does not move a branch, worktree, or live index. The caller must first
    read ``checkpoint_ref`` and ``expected_oid`` from the authoritative claim.
    """
    root = _repo_root(Path(repo))
    if not isinstance(expected_oid, str) or not re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})", expected_oid
    ):
        raise ValueError("expected_oid must be a full Git object ID")
    parts = checkpoint_ref.split("/")
    if (
        len(parts) != 6
        or parts[:3] != ["refs", "heads", "pr-chain-staging"]
        or not re.fullmatch(r"(?:issue|pr)-[1-9][0-9]*", parts[3])
        or not _SAFE_RUN_ID.fullmatch(parts[4])
        or not _SAFE_RUN_ID.fullmatch(parts[5])
    ):
        raise ValueError("checkpoint_ref is outside the checkpoint namespace")
    resource_repository = (
        resource.repository
        if hasattr(resource, "repository")
        else resource.get("repository", "")
    )
    resource_data = _resource_payload(resource, str(resource_repository))
    if parts[3] != f"{resource_data['kind']}-{resource_data['number']}":
        raise ValueError("checkpoint_ref belongs to a different issue or PR")
    check = subprocess.run(
        ["git", "-C", str(root), "check-ref-format", checkpoint_ref],
        check=False,
        capture_output=True,
    )
    if check.returncode:
        raise ValueError("checkpoint_ref is not a valid Git ref")
    if not remote or remote.startswith("-"):
        raise ValueError("remote must be a configured remote name")
    local_ref = f"refs/pr-chain-checkpoints/fetched/{expected_oid}"
    existing = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", local_ref],
        check=False,
        capture_output=True,
        text=True,
    )
    if existing.returncode == 0:
        if existing.stdout.strip() != expected_oid:
            raise CheckpointIntegrityError(
                "internal checkpoint ref points at a different object"
            )
        _git(root, "cat-file", "-e", f"{expected_oid}^{{commit}}")
        return expected_oid
    from shared_authority import run_git  # bounded and never prompting (#524)

    fetched = run_git(
        ["git", "-C", str(root), "fetch", "--no-tags", "--no-write-fetch-head",
         remote, f"+{checkpoint_ref}:{local_ref}"],
        text=False,
    )
    if fetched.returncode:
        detail = fetched.stderr.decode("utf-8", errors="replace").strip()
        raise CheckpointError(f"checkpoint fetch failed: {detail}")
    actual = _text(
        _git(root, "rev-parse", "--verify", local_ref), "fetched checkpoint ref"
    )
    if actual != expected_oid:
        _git(root, "update-ref", "-d", local_ref, actual, check=False)
        raise CheckpointIntegrityError(
            "fetched checkpoint SHA differs from the confirmed claim record"
        )
    _git(root, "cat-file", "-e", f"{expected_oid}^{{commit}}")
    return expected_oid


def _ls_names(repo: Path, *args: str, env: Mapping[str, str] | None = None) -> list[str]:
    raw = _git(repo, *args, env=env)
    names: list[str] = []
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        try:
            names.append(entry.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise CheckpointPolicyError("checkpoint paths must be valid UTF-8") from exc
    return names


def _allowed_untracked(
    root: Path, repo: Path, allowlist: Iterable[str], exclusions: Iterable[str]
) -> tuple[list[str], set[str]]:
    unignored = set(_ls_names(repo, "ls-files", "--others", "--exclude-standard", "-z"))
    allow = [_safe_relative(item) for item in allowlist]
    found: set[str] = set()
    ignored: set[str] = set()
    tracked = _ls_tracked(repo)
    for entry in allow:
        candidate = root / entry
        if not candidate.exists() and not candidate.is_symlink():
            continue
        if candidate.is_dir() and not candidate.is_symlink():
            for current, dirs, files in os.walk(candidate, followlinks=False):
                current_path = Path(current)
                dirs[:] = [d for d in dirs if d != ".git"]
                for name in files:
                    full = current_path / name
                    rel = full.relative_to(root).as_posix()
                    if (
                        rel not in tracked
                        and not _is_private_path(rel)
                        and not _excluded(rel, exclusions)
                    ):
                        found.add(rel)
                for name in list(dirs):
                    full = current_path / name
                    if full.is_symlink():
                        rel = full.relative_to(root).as_posix()
                        if (
                            rel not in tracked
                            and not _is_private_path(rel)
                            and not _excluded(rel, exclusions)
                        ):
                            found.add(rel)
            continue
        rel = entry
        if (
            rel not in tracked
            and not _is_private_path(rel)
            and not _excluded(rel, exclusions)
        ):
            found.add(rel)
    found = {path for path in found if path not in tracked}
    for path in found:
        if path not in unignored:
            ignored.add(path)
    return sorted(found), ignored


def _ls_tracked(repo: Path) -> set[str]:
    return set(_ls_names(repo, "ls-files", "-z"))


def _read_index_path(repo: Path) -> Path:
    value = _text(
        _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index"),
        "Git index path",
    )
    return Path(value)


def _json_state(value: Any) -> Any:
    try:
        packed = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CheckpointPolicyError(
            "workflow state must contain JSON values only"
        ) from exc
    if len(packed.encode("utf-8")) > 256 * 1024:
        raise CheckpointPolicyError("workflow state exceeds 256 KiB")

    def inspect(item: Any) -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                if _SENSITIVE_STATE_KEY.search(str(key)):
                    raise CheckpointPolicyError(
                        f"sensitive workflow-state field is not checkpointed: {key}"
                    )
                inspect(child)
        elif isinstance(item, list):
            for child in item:
                inspect(child)
        elif isinstance(item, str) and any(
            pattern.search(item.encode("utf-8")) for pattern in _SECRET_PATTERNS
        ):
            raise CheckpointPolicyError(
                "secret-like workflow-state value is not checkpointed"
            )

    inspect(value)
    return value


def _resource_payload(resource: Any, repository: str) -> dict[str, Any]:
    if hasattr(resource, "to_dict"):
        value = resource.to_dict()
    elif isinstance(resource, Mapping):
        value = dict(resource)
    else:
        raise ValueError("resource must be a ResourceIdentity or its mapping")
    if (
        set(value) != {"repository", "kind", "number"}
        or value["repository"] != repository
    ):
        raise ValueError("resource identity must match the checkpoint repository")
    if (
        value["kind"] not in {"issue", "pr"}
        or type(value["number"]) is not int
        or value["number"] < 1
    ):
        raise ValueError("resource identity must name an issue or PR")
    return {"repository": repository, "kind": value["kind"], "number": value["number"]}


def capture_checkpoint(
    worktree: str | Path,
    *,
    repository: str,
    resource: Any,
    generation: str,
    run_id: str,
    stage: str,
    config_version: str,
    workflow_state: Mapping[str, Any] | None = None,
    allow_untracked: Iterable[str] = (),
    exclusions: Iterable[str] = DEFAULT_EXCLUSIONS,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    operation_id: str | None = None,
) -> CheckpointSnapshot:
    """Capture staged and unstaged state without touching the live index or branch.

    Untracked files are included only when they are explicitly named by
    ``allow_untracked``. Ignored files can be opted in there as well, but the
    private-path and size checks still apply. Known secret formats are rejected;
    this is a denylist, not a general secret scanner.
    """
    root = _repo_root(Path(worktree))
    if (
        not repository
        or not generation
        or not run_id
        or not stage
        or not config_version
    ):
        raise ValueError(
            "repository, generation, run_id, stage and config_version are required"
        )
    resource_data = _resource_payload(resource, repository)
    if max_file_bytes < 1 or max_total_bytes < max_file_bytes:
        raise ValueError("invalid checkpoint size limits")
    exclusions = tuple(DEFAULT_EXCLUSIONS) + tuple(exclusions)
    operation_id = operation_id or uuid.uuid4().hex
    if not operation_id:
        raise ValueError("operation_id must not be empty")
    workflow_state = _json_state(dict(workflow_state or {}))
    base_oid = _text(_git(root, "rev-parse", "HEAD^{commit}"), "base commit")
    live_index = _read_index_path(root)
    try:
        index_before = hashlib.sha256(live_index.read_bytes()).digest()
    except FileNotFoundError:
        index_before = None
    if _git(root, "ls-files", "-u", "-z"):
        raise CheckpointPolicyError(
            "cannot checkpoint an index with unresolved merge entries"
        )

    # diff rewrites its index when timestamps look stale, as they do after restore_checkpoint, so it gets a copy (#654).
    with tempfile.TemporaryDirectory(prefix="pr-chain-index-") as temporary:
        index_copy = Path(temporary) / "index"
        if live_index.exists():
            shutil.copy2(live_index, index_copy)
        env = {"GIT_INDEX_FILE": str(index_copy)}
        tracked_changed = set(_ls_names(root, "diff", "--name-only", "-z", "HEAD", env=env))
    allowlisted, ignored_allowlisted = _allowed_untracked(
        root, root, allow_untracked, exclusions
    )
    candidate_paths = tracked_changed | set(allowlisted)
    fingerprints: dict[str, tuple[Any, ...] | None] = {}
    for rel in sorted(candidate_paths):
        _safe_relative(rel)
        if _is_private_path(rel) or _excluded(rel, exclusions):
            continue
        abs_path = root / rel
        if not _inside(root, abs_path.resolve(strict=False)):
            if abs_path.is_symlink():
                _check_symlink(rel, os.readlink(abs_path).encode("utf-8"))
            else:
                raise CheckpointPolicyError(f"path escapes worktree: {rel}")
        fingerprints[rel] = _fingerprint(abs_path, root, max_file_bytes)

    with tempfile.TemporaryDirectory(prefix="pr-chain-checkpoint-") as temporary:
        temp = Path(temporary)
        staged_index = temp / "staged.index"
        if live_index.exists():
            shutil.copy2(live_index, staged_index)
        else:
            _git(root, "read-tree", base_oid, env={"GIT_INDEX_FILE": str(staged_index)})

        # Restore excluded/private tracked paths in the isolated index to HEAD. This
        # avoids accidentally forwarding their staged contents in the artifact.
        base_paths = _tree_entries(
            root, _text(_git(root, "rev-parse", f"{base_oid}^{{tree}}"), "base tree")
        )
        for rel in sorted(tracked_changed):
            if _is_private_path(rel) or _excluded(rel, exclusions):
                if rel in base_paths:
                    _git(
                        root,
                        "reset",
                        "--quiet",
                        base_oid,
                        "--",
                        _pathspec(rel),
                        env={"GIT_INDEX_FILE": str(staged_index)},
                    )
                else:
                    _git(
                        root,
                        "update-index",
                        "--force-remove",
                        "--",
                        rel,
                        env={"GIT_INDEX_FILE": str(staged_index)},
                        check=False,
                    )

        staged_tree_oid = _text(
            _git(root, "write-tree", env={"GIT_INDEX_FILE": str(staged_index)}),
            "staged tree",
        )
        working_index = temp / "working.index"
        shutil.copy2(staged_index, working_index)
        # tracked_changed also names files that `git rm` took out of the index. Their removal is already in the copy,
        # and one path that Git does not know would make `git add -u` refuse every other one (#895).
        indexed = set(
            _ls_names(root, "ls-files", "-z", env={"GIT_INDEX_FILE": str(staged_index)})
        )
        include_tracked = [
            p
            for p in tracked_changed
            if p in indexed and not _is_private_path(p) and not _excluded(p, exclusions)
        ]
        if include_tracked:
            _git(
                root,
                "add",
                "-u",
                "--",
                *(_pathspec(p) for p in sorted(include_tracked)),
                env={"GIT_INDEX_FILE": str(working_index)},
            )
        for rel in allowlisted:
            if (
                rel in indexed
                or _is_private_path(rel)
                or _excluded(rel, exclusions)
            ):
                continue
            force = rel in ignored_allowlisted
            _git(
                root,
                "add",
                *(["-f"] if force else []),
                "--",
                _pathspec(rel),
                env={"GIT_INDEX_FILE": str(working_index)},
            )
        working_tree_oid = _text(
            _git(root, "write-tree", env={"GIT_INDEX_FILE": str(working_index)}),
            "working tree",
        )

        # Check that each captured source is still the exact file observed before
        # Git read it. This catches ordinary concurrent edits during capture.
        for rel, before in fingerprints.items():
            after = _fingerprint(root / rel, root, max_file_bytes)
            if before != after:
                raise ConcurrentWorktreeChange(
                    f"worktree changed during checkpoint capture: {rel}"
                )

        file_count, total_bytes, symlinks = _tree_inventory(
            root,
            base_oid,
            (staged_tree_oid, working_tree_oid),
            exclusions=exclusions,
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )

        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "repository": repository,
            "resource": resource_data,
            "generation": generation,
            "run_id": run_id,
            "operation_id": operation_id,
            "base_oid": base_oid,
            "staged_tree_oid": staged_tree_oid,
            "working_tree_oid": working_tree_oid,
            "stage": stage,
            "config_version": config_version,
            "workflow_state": workflow_state,
            "file_count": file_count,
            "total_bytes": total_bytes,
            "symlink_count": symlinks,
        }
        digest = hashlib.sha256(_canonical_json(manifest)).hexdigest()
        manifest["digest"] = digest
        proc = subprocess.run(
            ["git", "-C", str(root), "hash-object", "-w", "--stdin"],
            check=False,
            input=_canonical_json(manifest),
            capture_output=True,
        )
        if proc.returncode:
            raise CheckpointError("could not write checkpoint manifest blob")
        manifest_blob = proc.stdout.decode("ascii").strip()
        tree_proc = subprocess.run(
            ["git", "-C", str(root), "mktree"],
            check=False,
            input=f"100644 blob {manifest_blob}\tmanifest.json\n".encode(),
            capture_output=True,
        )
        if tree_proc.returncode:
            raise CheckpointError("could not assemble checkpoint artifact tree")
        notes_tree = tree_proc.stdout.decode("ascii").strip()
        message = f"pr-chain checkpoint {operation_id}\n"
        staged_commit = _artifact_commit(root, staged_tree_oid, (base_oid,), message)
        working_commit = _artifact_commit(root, working_tree_oid, (staged_commit,), message)
        notes_commit = _artifact_commit(root, notes_tree, (), message)
        commit_oid = _artifact_commit(root, notes_tree, (notes_commit, working_commit), message)

    try:
        current = hashlib.sha256(live_index.read_bytes()).digest()
    except FileNotFoundError:
        current = None
    if current != index_before:
        raise ConcurrentWorktreeChange(
            "live Git index changed while checkpoint was captured"
        )
    current_head = _text(_git(root, "rev-parse", "HEAD^{commit}"), "current commit")
    if current_head != base_oid:
        raise ConcurrentWorktreeChange("HEAD changed while checkpoint was captured")
    return CheckpointSnapshot(
        root,
        commit_oid,
        base_oid,
        staged_tree_oid,
        working_tree_oid,
        digest,
        operation_id,
        generation,
        run_id,
        manifest,
        tuple(exclusions),
        max_file_bytes,
        max_total_bytes,
    )


def _artifact_commit(root: Path, tree: str, parents: Iterable[str], message: str) -> str:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "pr-chain checkpoint",
            "GIT_AUTHOR_EMAIL": "checkpoint@invalid",
            "GIT_COMMITTER_NAME": "pr-chain checkpoint",
            "GIT_COMMITTER_EMAIL": "checkpoint@invalid",
        }
    )
    env.pop("GIT_AUTHOR_DATE", None)
    env.pop("GIT_COMMITTER_DATE", None)
    proc = subprocess.run(
        ["git", "-C", str(root), "commit-tree", tree, *(arg for oid in parents for arg in ("-p", oid))],
        check=False,
        input=message.encode(),
        capture_output=True,
        env=env,
    )
    if proc.returncode:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise CheckpointError(f"could not write checkpoint artifact commit: {detail}")
    return proc.stdout.decode("ascii").strip()


def _artifact_parts(repo: Path, checkpoint_oid: str) -> tuple[int, str, str, str, str]:
    """(schema version, base commit, staged tree, working tree, manifest blob) by the shape of the saved commit."""

    def parents(oid: str) -> list[str]:
        fields = _text(_git(repo, "rev-list", "--parents", "-n", "1", oid), "checkpoint commit").split()
        if not fields or fields[0] != oid:
            raise CheckpointIntegrityError("checkpoint is not an artifact commit")
        return fields[1:]

    def tree(oid: str) -> str:
        return _text(_git(repo, "rev-parse", f"{oid}^{{tree}}"), "checkpoint artifact tree")

    above = parents(checkpoint_oid)
    entries = _tree_root_entries(repo, tree(checkpoint_oid))
    names = {"manifest.json"} if len(above) == 2 else {"working", "staged", "manifest.json"}
    if len(above) not in (1, 2) or set(entries) != names:
        raise CheckpointIntegrityError("checkpoint artifact has an unexpected shape")
    if any(entry[:2] != (("100644", "blob") if name == "manifest.json" else ("040000", "tree"))
           for name, entry in entries.items()):
        raise CheckpointIntegrityError("checkpoint artifact entries have unexpected modes")
    manifest = entries["manifest.json"][2]
    if len(above) == 1:
        return 1, above[0], entries["staged"][2], entries["working"][2], manifest
    notes, working = above
    staged = parents(working)
    base = parents(staged[0]) if len(staged) == 1 else []
    if len(base) != 1 or parents(notes) or tree(notes) != tree(checkpoint_oid):
        raise CheckpointIntegrityError("checkpoint artifact has an unexpected history")
    return 2, base[0], tree(staged[0]), tree(working), manifest


def _load_artifact(
    repo: Path,
    checkpoint_oid: str,
    *,
    repository: str | None,
    resource: Mapping[str, Any] | None,
    generation: str | None,
    run_id: str | None,
    config_version: str | tuple[str, ...] | None,
    exclusions: Iterable[str],
    max_file_bytes: int,
    max_total_bytes: int,
) -> tuple[dict[str, Any], str, str, str]:
    version, commit_base, staged, working, manifest_blob = _artifact_parts(repo, checkpoint_oid)
    try:
        manifest = json.loads(
            _git(repo, "cat-file", "blob", manifest_blob).decode("utf-8")
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise CheckpointIntegrityError("checkpoint manifest is invalid JSON") from exc
    required_fields = {
        "schema_version",
        "repository",
        "resource",
        "generation",
        "run_id",
        "operation_id",
        "base_oid",
        "staged_tree_oid",
        "working_tree_oid",
        "stage",
        "config_version",
        "workflow_state",
        "file_count",
        "total_bytes",
        "symlink_count",
        "digest",
    }
    if not isinstance(manifest, dict) or set(manifest) != required_fields:
        raise CheckpointIntegrityError("checkpoint manifest has an unexpected shape")
    given_digest = manifest.pop("digest")
    actual_digest = hashlib.sha256(_canonical_json(manifest)).hexdigest()
    manifest["digest"] = given_digest
    if given_digest != actual_digest:
        raise CheckpointIntegrityError("checkpoint manifest digest does not match")
    if (
        manifest["schema_version"] != version
        or manifest["base_oid"] != commit_base
        or manifest["working_tree_oid"] != working
        or manifest["staged_tree_oid"] != staged
    ):
        raise CheckpointIntegrityError(
            "checkpoint manifest does not match artifact commit"
        )
    if repository is not None and manifest["repository"] != repository:
        raise CheckpointIntegrityError("checkpoint belongs to a different repository")
    if (
        not isinstance(manifest["resource"], dict)
        or manifest["resource"].get("repository") != manifest["repository"]
    ):
        raise CheckpointIntegrityError("checkpoint has invalid resource identity")
    if resource is not None and manifest["resource"] != dict(resource):
        raise CheckpointIntegrityError("checkpoint belongs to a different issue or PR")
    if generation is not None and manifest["generation"] != generation:
        raise CheckpointIntegrityError(
            "checkpoint generation does not match the confirmed record"
        )
    if run_id is not None and manifest["run_id"] != run_id:
        raise CheckpointIntegrityError(
            "checkpoint run ID does not match the confirmed record"
        )
    accepted = (config_version,) if isinstance(config_version, str) else config_version
    if accepted is not None and manifest["config_version"] not in accepted:
        raise CheckpointConfigurationMismatch(
            "checkpoint configuration version does not match"
        )
    if (
        type(manifest["schema_version"]) is not int
        or not isinstance(manifest["generation"], str)
        or not manifest["generation"]
        or not isinstance(manifest["run_id"], str)
        or not manifest["run_id"]
        or not isinstance(manifest["operation_id"], str)
        or not manifest["operation_id"]
        or not isinstance(manifest["stage"], str)
        or not manifest["stage"]
        or not isinstance(manifest["config_version"], str)
        or not manifest["config_version"]
        or type(manifest["file_count"]) is not int
        or type(manifest["total_bytes"]) is not int
        or type(manifest["symlink_count"]) is not int
        or not isinstance(manifest["digest"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", manifest["digest"])
    ):
        raise CheckpointIntegrityError("checkpoint manifest contains invalid fields")
    if not isinstance(manifest["workflow_state"], dict):
        raise CheckpointIntegrityError("checkpoint workflow state is not an object")
    _json_state(manifest["workflow_state"])
    file_count, total_bytes, symlink_count = _tree_inventory(
        repo,
        commit_base,
        (staged, working),
        exclusions=exclusions,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )
    if (
        file_count != manifest["file_count"]
        or total_bytes != manifest["total_bytes"]
        or symlink_count != manifest["symlink_count"]
    ):
        raise CheckpointIntegrityError(
            "checkpoint file inventory does not match its manifest or policy"
        )
    return manifest, commit_base, staged, working


def validate_checkpoint(
    repo: str | Path,
    checkpoint_oid: str,
    *,
    repository: str,
    resource: Any,
    generation: str,
    run_id: str,
    config_version: str | tuple[str, ...] | None = None,
    exclusions: Iterable[str] = DEFAULT_EXCLUSIONS,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> CheckpointSnapshot:
    """Validate a remotely fetched checkpoint and return its verified metadata."""
    root = _repo_root(Path(repo))
    resource_data = _resource_payload(resource, repository)
    manifest, base_oid, staged, working = _load_artifact(
        root,
        checkpoint_oid,
        repository=repository,
        resource=resource_data,
        generation=generation,
        run_id=run_id,
        config_version=config_version,
        exclusions=tuple(DEFAULT_EXCLUSIONS) + tuple(exclusions),
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )
    return CheckpointSnapshot(
        root,
        checkpoint_oid,
        base_oid,
        staged,
        working,
        manifest["digest"],
        manifest["operation_id"],
        generation,
        run_id,
        manifest,
        tuple(DEFAULT_EXCLUSIONS) + tuple(exclusions),
        max_file_bytes,
        max_total_bytes,
    )


def restore_checkpoint(
    repo: str | Path,
    checkpoint_oid: str,
    destination: str | Path,
    *,
    repository: str,
    resource: Any,
    generation: str,
    run_id: str,
    config_version: str | tuple[str, ...] | None = None,
    exclusions: Iterable[str] = DEFAULT_EXCLUSIONS,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> RestoreResult:
    """Restore into a new detached worktree, preserving index and working-tree deltas."""
    root = _repo_root(Path(repo))
    resource_data = _resource_payload(resource, repository)
    manifest, base_oid, staged_tree, working_tree = _load_artifact(
        root,
        checkpoint_oid,
        repository=repository,
        resource=resource_data,
        generation=generation,
        run_id=run_id,
        config_version=config_version,
        exclusions=tuple(DEFAULT_EXCLUSIONS) + tuple(exclusions),
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )
    destination = Path(destination).resolve()
    if destination.exists():
        raise CheckpointError(f"restore destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    added = False
    try:
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "worktree",
                "add",
                "--detach",
                str(destination),
                base_oid,
            ],
            check=True,
            capture_output=True,
        )
        added = True
        # The fresh worktree starts at base. First materialize the saved working
        # tree and then set its index to the separately saved staged tree.
        _git(destination, "read-tree", "--reset", "-u", working_tree)
        _git(destination, "read-tree", staged_tree)
    except BaseException:
        if added:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "worktree",
                    "remove",
                    "--force",
                    str(destination),
                ],
                check=False,
                capture_output=True,
            )
        raise
    return RestoreResult(
        destination, base_oid, checkpoint_oid, staged_tree, working_tree, manifest
    )


def restore_for_resource(
    authority: Any,
    owner_snapshot: Any,
    resource: Any,
    destination: str | Path,
    *,
    worktree_root: str | Path,
    config_version: str | tuple[str, ...] | None = None,
    exclusions: Iterable[str] = DEFAULT_EXCLUSIONS,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> RestoreResult | None:
    """Fetch and restore the latest confirmed checkpoint for a verified owner.

    ``destination`` names the workflow's persistent issue/PR area; restored Git
    worktrees are always created as new siblings under ``worktree_root`` so the
    existing workflow state and any older worktree are left intact.
    """
    try:
        from shared_authority import ClaimLifecycle, LostOwnership
    except ImportError as exc:
        raise CheckpointError("shared authority types are unavailable") from exc
    if hasattr(resource, "to_dict"):
        resource_data = resource.to_dict()
    else:
        resource_data = dict(resource)
    repository = str(resource_data.get("repository", ""))
    if not repository:
        raise ValueError("resource must contain a repository")
    for attempt in range(3):
        current = authority.read(resource)
        if current is None:
            raise LostOwnership("shared claim disappeared before checkpoint restore")
        if (
            current.record.generation != owner_snapshot.record.generation
            or current.record.run_id != owner_snapshot.record.run_id
        ):
            raise LostOwnership(
                "shared claim generation changed before checkpoint restore"
            )
        if current.record.lifecycle not in (
            ClaimLifecycle.CLAIMED,
            ClaimLifecycle.WORKING,
        ):
            raise LostOwnership(
                f"shared claim is {current.record.lifecycle.value}; restore requires active ownership"
            )
        ref = current.record.checkpoint_ref
        oid = current.record.checkpoint_oid
        operation_id = current.record.checkpoint_operation_id
        if not ref or not oid or not operation_id:
            return None

        store = authority.store
        repo = Path(store.repo_path)
        remote = str(getattr(store, "remote", "origin"))
        fetch_checkpoint(repo, ref, oid, resource=resource, remote=remote)
        manifest, _base_oid, _staged, _working = _load_artifact(
            _repo_root(repo),
            oid,
            repository=repository,
            resource=resource_data,
            generation=None,
            run_id=None,
            config_version=config_version,
            exclusions=tuple(DEFAULT_EXCLUSIONS) + tuple(exclusions),
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
        if manifest["operation_id"] != operation_id:
            raise CheckpointIntegrityError(
                "checkpoint artifact operation ID does not match authoritative claim"
            )
        if ref != checkpoint_ref_for(
            resource, manifest["generation"], manifest["run_id"]
        ):
            raise CheckpointIntegrityError(
                "checkpoint ref is not scoped to its recorded owner generation"
            )
        latest = authority.read(resource)
        if (
            latest is None
            or latest.record.generation != current.record.generation
            or latest.record.run_id != current.record.run_id
        ):
            raise LostOwnership(
                "shared claim generation changed during checkpoint fetch"
            )
        if (
            latest.record.checkpoint_ref,
            latest.record.checkpoint_oid,
            latest.record.checkpoint_operation_id,
        ) != (ref, oid, operation_id):
            if attempt < 2:
                continue
            raise CheckpointError("checkpoint pointer kept changing during restore")

        requested = Path(destination).resolve()
        worktree_root = Path(worktree_root).resolve()
        if _inside(_repo_root(repo), worktree_root):
            raise CheckpointError(
                "recovery worktrees must live outside the authority checkout"
            )
        worktree_root.mkdir(parents=True, exist_ok=True)
        kind = str(resource_data["kind"])
        number = int(resource_data["number"])
        target = (
            worktree_root
            / f"shared-restore-{kind}-{number}-{current.record.run_id}-{oid[:12]}"
        )
        if target.exists():
            raise CheckpointError(f"recovery worktree already exists: {target}")
        # ``destination`` is intentionally not used as a filesystem target: in the
        # chain it is a persistent state directory and may already exist.
        _ = requested
        return restore_checkpoint(
            repo,
            oid,
            target,
            repository=repository,
            resource=resource_data,
            generation=manifest["generation"],
            run_id=manifest["run_id"],
            config_version=config_version,
            exclusions=exclusions,
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
    return None


def read_checkpoint_manifest_for_resource(
    authority: Any,
    resource: Any,
    *,
    config_version: str | tuple[str, ...] | None = None,
    exclusions: Iterable[str] = DEFAULT_EXCLUSIONS,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> RemoteCheckpointState | None:
    """Read a durable checkpoint without creating a worktree.

    This is used to discover parked PRs on a fresh controller and to check
    whether a remote wake condition was satisfied. It accepts checkpoints from
    prior ownership generations, but verifies their manifest against the exact
    currently confirmed ref, object ID and operation ID before returning it.
    """
    if hasattr(resource, "to_dict"):
        resource_data = resource.to_dict()
    else:
        resource_data = dict(resource)
    repository = str(resource_data.get("repository", ""))
    if not repository:
        raise ValueError("resource must contain a repository")
    for attempt in range(3):
        current = authority.read(resource)
        if current is None:
            return None
        ref = current.record.checkpoint_ref
        oid = current.record.checkpoint_oid
        operation_id = current.record.checkpoint_operation_id
        if not ref or not oid or not operation_id:
            return None

        store = authority.store
        repo = Path(store.repo_path)
        remote = str(getattr(store, "remote", "origin"))
        read_checkpoint_oid = getattr(store, "read_checkpoint_ref_oid", None)
        if callable(read_checkpoint_oid):
            remote_oid = read_checkpoint_oid(ref)
            if remote_oid is None:
                return None
            if remote_oid != oid:
                raise CheckpointIntegrityError(
                    "checkpoint ref no longer points to the confirmed claim object"
                )
        fetch_checkpoint(repo, ref, oid, resource=resource, remote=remote)
        manifest, _base_oid, _staged, _working = _load_artifact(
            _repo_root(repo),
            oid,
            repository=repository,
            resource=resource_data,
            generation=None,
            run_id=None,
            config_version=config_version,
            exclusions=tuple(DEFAULT_EXCLUSIONS) + tuple(exclusions),
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
        if manifest["operation_id"] != operation_id:
            raise CheckpointIntegrityError(
                "checkpoint operation ID does not match authoritative claim"
            )
        if ref != checkpoint_ref_for(
            resource, manifest["generation"], manifest["run_id"]
        ):
            raise CheckpointIntegrityError(
                "checkpoint ref is not scoped to its recorded owner generation"
            )
        latest = authority.read(resource)
        if latest is None:
            raise CheckpointIntegrityError("claim disappeared during checkpoint read")
        if (
            latest.record.checkpoint_ref,
            latest.record.checkpoint_oid,
            latest.record.checkpoint_operation_id,
        ) == (ref, oid, operation_id):
            return RemoteCheckpointState(latest, manifest)
        if attempt == 2:
            raise CheckpointError(
                "checkpoint pointer kept changing during manifest read"
            )
    return None


def _check_unpublished_history(repo: Path, remote: str, snapshot: CheckpointSnapshot) -> None:
    # A checkpoint's parent is the worker's HEAD. Every intervening commit
    # travels with it, even if the agent removed a file before its latest commit.
    # These exclusions are the controller's verified/fetched history. The
    # isolated worker cannot write the controller's refs or its tracking branches.
    revisions = _git(repo, "rev-list", snapshot.base_oid, "--not", f"--remotes={remote}",
                     "--glob=refs/pr-chain-cache/*").splitlines()
    total = int(snapshot.manifest["total_bytes"])
    for revision in revisions:
        oid = revision.decode("ascii")
        parents = _git(repo, "show", "-s", "--format=%P", oid).split()
        if parents:
            parent = parents[0].decode("ascii")
        else:
            parent = subprocess.check_output(
                ["git", "-C", str(repo), "hash-object", "-w", "-t", "tree", "--stdin"], input=b"",
            ).decode("ascii").strip()
        size, _ = _check_tree(repo, parent, oid, exclusions=snapshot.exclusions,
                              max_file_bytes=snapshot.max_file_bytes)
        total += size
        if total > snapshot.max_total_bytes:
            raise CheckpointPolicyError("unpublished history exceeds the checkpoint byte limit")


def publish_checkpoint(
    authority: Any,
    resource: Any,
    snapshot: CheckpointSnapshot,
    *,
    checkpoint_ref: str,
    expected_checkpoint_oid: str | None,
) -> PublicationResult:
    """Atomically publish the artifact and advance its claim through SharedAuthority.

    The authority publishes the commit object and claim update with exact expected
    ref values. A transport error is reconciled through an uncached authoritative
    read; unresolved outcomes remain ``pending`` and are never labeled confirmed.
    """
    operation_id = snapshot.operation_id
    if checkpoint_ref != checkpoint_ref_for(
        resource, snapshot.generation, snapshot.run_id
    ):
        raise ValueError("checkpoint_ref must be the per-run checkpoint ref")
    if snapshot.manifest.get("resource") != _resource_payload(
        resource, str(snapshot.manifest.get("repository"))
    ):
        raise ValueError("checkpoint artifact is for a different resource")
    if expected_checkpoint_oid is not None and not re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})", expected_checkpoint_oid
    ):
        raise ValueError("expected_checkpoint_oid must be a full Git object ID")
    ref_check = subprocess.run(
        ["git", "-C", str(snapshot.repo), "check-ref-format", checkpoint_ref],
        check=False,
        capture_output=True,
    )
    if ref_check.returncode:
        raise ValueError("checkpoint_ref is not a valid Git ref")
    # An isolated worker has its own Git object store. Import the captured
    # artifact into the controller before it pushes the fenced transaction.
    store_repo = getattr(getattr(authority, "store", None), "repo_path", None)
    if store_repo is not None:
        exists = subprocess.run(
            ["git", "-C", str(store_repo), "cat-file", "-e", f"{snapshot.commit_oid}^{{commit}}"],
            capture_output=True, check=False,
        )
        if exists.returncode:
            _git(
                Path(store_repo), "-c", "protocol.file.allow=always", "fetch",
                "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                snapshot.repo.resolve().as_uri(), snapshot.commit_oid,
                env={"GIT_ALLOW_PROTOCOL": "file"},
            )
        _check_unpublished_history(Path(store_repo), authority.store.remote, snapshot)
    try:
        result = authority.guarded_update_refs(
            resource,
            snapshot.generation,
            snapshot.run_id,
            {checkpoint_ref: (expected_checkpoint_oid, snapshot.commit_oid)},
            operation_id=operation_id,
            checkpoint_ref=checkpoint_ref,
            checkpoint_oid=snapshot.commit_oid,
        )
    except Exception as exc:  # noqa: BLE001 - transport errors require authoritative reconciliation.
        confirmed = _authority_has_checkpoint(
            authority, resource, checkpoint_ref, snapshot
        )
        if confirmed:
            return PublicationResult(
                "confirmed",
                snapshot.commit_oid,
                operation_id,
                "confirmed by authoritative read",
            )
        if type(exc).__name__ in {"LostOwnership", "OwnershipLost"}:
            return PublicationResult(
                "rejected",
                snapshot.commit_oid,
                operation_id,
                "worker generation no longer owns the claim",
            )
        return PublicationResult(
            "pending",
            snapshot.commit_oid,
            operation_id,
            f"ambiguous response: {type(exc).__name__}: {exc}",
        )
    if result is False:
        if _authority_has_checkpoint(authority, resource, checkpoint_ref, snapshot):
            return PublicationResult(
                "confirmed",
                snapshot.commit_oid,
                operation_id,
                "already confirmed by authoritative read",
            )
        return PublicationResult(
            "rejected",
            snapshot.commit_oid,
            operation_id,
            "expected checkpoint ref changed",
        )
    if _snapshot_confirms(result, checkpoint_ref, snapshot):
        return PublicationResult("confirmed", snapshot.commit_oid, operation_id)
    # A successful transport response is not enough if it does not contain a
    # result proving that the intended checkpoint reached authoritative state.
    if result is True:
        return PublicationResult(
            "confirmed", snapshot.commit_oid, operation_id, "authority confirmed update"
        )
    if _authority_has_checkpoint(authority, resource, checkpoint_ref, snapshot):
        return PublicationResult(
            "confirmed",
            snapshot.commit_oid,
            operation_id,
            "confirmed by authoritative read",
        )
    return PublicationResult(
        "pending",
        snapshot.commit_oid,
        operation_id,
        "authority response did not prove exact checkpoint state",
    )


def _snapshot_confirms(value: Any, ref: str, snapshot: CheckpointSnapshot) -> bool:
    record = getattr(value, "record", None)
    if record is None and isinstance(value, Mapping):
        record = value.get("record", value)
    return _record_confirms(record, ref, snapshot)


def _record_confirms(record: Any, ref: str, snapshot: CheckpointSnapshot) -> bool:
    if record is None:
        return False
    if isinstance(record, Mapping):
        get = record.get
    else:
        get = lambda key, default=None: getattr(record, key, default)
    checkpoint_operation_id = get("checkpoint_operation_id")
    operation_matches = (
        checkpoint_operation_id == snapshot.operation_id
        if checkpoint_operation_id is not None
        else get("operation_id") == snapshot.operation_id
    )
    return (
        get("checkpoint_ref") == ref
        and get("checkpoint_oid") == snapshot.commit_oid
        and operation_matches
    )


def _authority_has_checkpoint(
    authority: Any, resource: Any, ref: str, snapshot: CheckpointSnapshot
) -> bool:
    try:
        current = authority.read(resource)
    except Exception:  # noqa: BLE001 - an inaccessible authority cannot confirm publication.
        return False
    return _snapshot_confirms(current, ref, snapshot)


# Seconds a run waits for its next ownership heartbeat or its own in-flight comment before reconciliation.
OWNERSHIP_WAIT = config.tune("ownership_wait_seconds")


class WorkerSupervisor:
    """Run independent heartbeat/checkpoint timers while the worker remains live.

    The callbacks execute serially. ``heartbeat`` must use a generation-fenced
    authority update and may return ``False`` or raise ``OwnershipLost`` when the
    claim no longer belongs to this worker. Progress belongs to the agent/stage
    subsystem and is deliberately not inferred from these liveness events.
    """

    def __init__(
        self,
        *,
        heartbeat: Callable[[], Any],
        checkpoint: Callable[[], Any] | None = None,
        heartbeat_interval: float = 15 * 60,
        checkpoint_interval: float = 15 * 60,
        worker_alive: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = time.monotonic,
        poll_interval: float = 0.25,
        heartbeat_retry_interval: float | None = None,
    ):
        if heartbeat_retry_interval is None:
            heartbeat_retry_interval = config.tune("heartbeat_retry_seconds")
        if (
            heartbeat_interval <= 0
            or checkpoint_interval <= 0
            or poll_interval <= 0
            or heartbeat_retry_interval <= 0
        ):
            raise ValueError("supervisor intervals must be positive")
        self.heartbeat = heartbeat
        self.checkpoint = checkpoint
        self.heartbeat_interval = heartbeat_interval
        self.checkpoint_interval = checkpoint_interval
        self.worker_alive = worker_alive
        self.clock = clock
        self.poll_interval = poll_interval
        self.heartbeat_retry_interval = heartbeat_retry_interval
        self.events: list[SupervisorEvent] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._next_heartbeat = 0.0
        self._next_checkpoint = 0.0
        self._lost = False
        self._ownership_verified = False

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def ownership_lost(self) -> bool:
        return self._lost

    @property
    def ownership_verified(self) -> bool:
        return self._ownership_verified and not self._lost and not self._stop.is_set()

    def assert_owned(self) -> None:
        """Gate a publish/work step on a successful, recent fenced heartbeat.

        One failed heartbeat call says nothing about the claim, so this waits for the next one (#797). A lost claim, a stopped
        supervisor and one without a heartbeat thread are refused at once.
        """
        deadline = time.monotonic() + config.tune("ownership_wait_seconds")
        while not self.ownership_verified:
            thread = self._thread
            answer_comes = thread is not None and thread.is_alive() and thread is not threading.current_thread()
            if self._lost or not answer_comes or self._stop.wait(self.poll_interval) or time.monotonic() >= deadline:
                raise OwnershipLost("shared ownership is not currently verified")

    def checkpoint_now(self) -> Any:
        """Run one serialized checkpoint while the worker still owns its claim."""
        if self.checkpoint is None or self._stop.is_set():
            return None
        now = self.clock()
        with self._lock:
            if self._stop.is_set() or not self._ownership_verified:
                return None
            if not self.worker_alive():
                self.events.append(SupervisorEvent("lifecycle", now, "worker_lost"))
                self.stop(timeout=0)
                return None
            try:
                value = self.checkpoint()
            except OwnershipLost as exc:
                self._lost = True
                self._ownership_verified = False
                self.events.append(
                    SupervisorEvent("checkpoint", now, "ownership_lost", str(exc))
                )
                self.stop(timeout=0)
                return None
            except Exception as exc:  # noqa: BLE001 - failed final snapshots must not become parked state.
                self.events.append(
                    SupervisorEvent(
                        "checkpoint", now, "failed", f"{type(exc).__name__}: {exc}"
                    )
                )
                return None
            status = getattr(value, "status", None)
            result = (
                status
                if status in {"confirmed", "pending", "rejected"}
                else "confirmed"
            )
            self.events.append(SupervisorEvent("checkpoint", now, result))
            return value

    def start(self, *, background: bool = True) -> WorkerSupervisor:
        if self._started:
            raise RuntimeError("worker supervisor can only be started once")
        self._started = True
        now = self.clock()
        self._next_heartbeat = now
        self._next_checkpoint = now if self.checkpoint is not None else float("inf")
        if background:
            # Establish ownership before returning to the engine, so no stage can
            # begin while its first heartbeat is still queued on another thread.
            self.tick(now)
            if self._stop.is_set():
                return self
            self._thread = threading.Thread(
                target=self._run, name="pr-chain-worker-supervisor", daemon=True
            )
            self._thread.start()
        else:
            self.tick(now)
        return self

    def tick(self, now: float | None = None) -> None:
        """Execute due events once; public to support deterministic schedulers/tests."""
        if self._stop.is_set():
            return
        now = self.clock() if now is None else now
        if not self.worker_alive():
            self.events.append(SupervisorEvent("lifecycle", now, "worker_lost"))
            self.stop()
            return
        with self._lock:
            if self._stop.is_set():
                return
            # Heartbeats and checkpoint state writes share this lock. If both are
            # due, the heartbeat goes first and the checkpoint uses its new state.
            if now >= self._next_heartbeat:
                if not self._call("heartbeat", self.heartbeat, now, ownership=True):
                    return
                interval = (
                    self.heartbeat_interval
                    if self._ownership_verified
                    else min(self.heartbeat_interval, self.heartbeat_retry_interval)
                )
                self._next_heartbeat = now + interval
            if (
                self.checkpoint is not None
                and self._ownership_verified
                and now >= self._next_checkpoint
            ):
                if not self._call("checkpoint", self.checkpoint, now, ownership=False):
                    return
                self._next_checkpoint = now + self.checkpoint_interval

    def _call(
        self, kind: str, callback: Callable[[], Any], now: float, *, ownership: bool
    ) -> bool:
        try:
            value = callback()
            if ownership and value is False:
                self._lost = True
                self._ownership_verified = False
                self.events.append(SupervisorEvent(kind, now, "ownership_lost"))
                self.stop()
                return False
            if ownership:
                self._ownership_verified = True
                result = "confirmed"
            else:
                status = getattr(value, "status", None)
                result = (
                    status
                    if status in {"confirmed", "pending", "rejected"}
                    else (
                        "skipped"
                        if value is None
                        else ("confirmed" if value is not False else "not_confirmed")
                    )
                )
            self.events.append(SupervisorEvent(kind, now, result))
            return True
        except OwnershipLost as exc:
            self._lost = True
            self._ownership_verified = False
            self.events.append(SupervisorEvent(kind, now, "ownership_lost", str(exc)))
            self.stop()
            return False
        except Exception as exc:  # noqa: BLE001 - preserve liveness loop after transient callback errors.
            if ownership and type(exc).__name__ in {"LostOwnership", "OwnershipLost"}:
                self._lost = True
                self._ownership_verified = False
                self.events.append(
                    SupervisorEvent(kind, now, "ownership_lost", str(exc))
                )
                self.stop()
                return False
            if ownership:
                # A timeout is ambiguous: pause work/publishing until a later
                # heartbeat establishes the current generation again.
                self._ownership_verified = False
            self.events.append(
                SupervisorEvent(kind, now, "failed", f"{type(exc).__name__}: {exc}")
            )
            return True

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval):
            self.tick()

    def stop(self, *, timeout: float | None = ...) -> None:
        if timeout is ...:
            timeout = config.tune("checkpoint_stop_timeout_seconds")
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def release(self) -> None:
        """Stop cleanly when ownership is intentionally released or parked."""
        self.stop()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
