"""Credential-isolated local worker execution for shared workflows.

Workers run in either a bubblewrap namespace or a local Docker container with
only private workspace, explicit input/output copies and runtime files. Host
checkout, credentials and Docker socket are never mounted into the worker.
Unsupported platforms and remote runner transports fail closed.
"""
from __future__ import annotations

import fcntl
import ctypes
import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

if __package__:
    from . import config, procs
else:
    import config
    import procs

class WorkerIsolationError(RuntimeError):
    """The worker could not be started inside the required isolation boundary."""


_SAFE_ENV = frozenset({
    "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TERM", "NO_COLOR",
    "FORCE_COLOR", "CI", "PYTHONUTF8",
})
_SECRET_SUFFIXES = ("_TOKEN", "_KEY", "_SECRET", "_PASSWORD", "_PASS", "_CREDENTIAL")
_SECRET_NAMES = frozenset({
    "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GH_HOST", "GH_CONFIG_DIR",
    "SSH_AUTH_SOCK", "GIT_ASKPASS", "GIT_TERMINAL_PROMPT", "CODEX_HOME", "CLAUDE_CONFIG_DIR",
})
_MODEL_AUTH_ENV = frozenset({
    "OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY", "GOOGLE_API_KEY",
    "GEMINI_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "COHERE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
})
_SECRET_FILE = re.compile(r"(?i)(^|[/\\])(?:\.env(?:\.|$)|credentials?(?:\.|$)|secrets?(?:\.|$)|id_(?:rsa|dsa|ecdsa|ed25519)$|.*\.(?:pem|key|p12|pfx))")
_CONTROLLER_NAMES = frozenset({
    ".git", "control", "claim", "no-gh", "out.jsonl", "err.txt", "pid", "control-hold.json",
    "control-handoff.md", "shared-owner.json", "publisher.json", "worker-state.json", "checkpoint-state.json",
    "screenshot-evidence.json", ".read-only-review.json", ".readonly-review.json",
})
_WORKER_DOCKER_CLEANUP_TIMEOUT = 8


def _run(args: Sequence[str], *, cwd: Path | None = None, data: bytes | None = None,
         check: bool = True, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    command_env = {**os.environ, **(env or {})}
    command_env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    })
    result = subprocess.run(args, cwd=cwd, input=data, capture_output=True,
                            check=False, env=command_env)
    if check and result.returncode:
        detail = (result.stderr or result.stdout).decode("utf-8", "replace")[-500:]
        raise WorkerIsolationError(f"worker workspace setup failed: {' '.join(map(str, args[:4]))}: {detail}")
    return result


def _git(path: Path, *args: str, check: bool = True, data: bytes | None = None,
         env: Mapping[str, str] | None = None) -> str:
    return _run(["git", "-C", str(path), *args], data=data, check=check, env=env).stdout.decode().strip()


def _copy_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        destination.symlink_to(os.readlink(source))
    elif source.is_file():
        shutil.copy2(source, destination, follow_symlinks=False)
    else:
        raise WorkerIsolationError(f"only regular files and directories can be copied into a worker: {source}")


def _is_secret_file(path: str) -> bool:
    """Whether a tracked path's name marks a secret file, beyond the checkpoint's own private-path rules.

    Only the final name of an env template or of a secrets.py-style module is exempt; its directories and any key
    suffix inside the name still count (#539).
    """
    checkpoint = _checkpoint_module()
    parent, _, name = path.rpartition("/")
    if checkpoint._is_env_template(name):
        name = ""
    elif checkpoint._is_source_module(name):
        name = re.sub(r"(?i)^(?:credentials?|secrets?)\.", "module.", name)
    return bool(_SECRET_FILE.search(f"{parent}/{name}"))


def _copy_tree(source: Path, destination: Path, *, ignore_git: bool = False,
               exclude_controller: bool = False) -> None:
    if source.is_symlink() or not source.is_dir():
        raise WorkerIsolationError(f"worker mount must be a real directory: {source}")
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        if ((ignore_git and child.name == ".git")
                or _SECRET_FILE.search(child.name)
                or (exclude_controller and child.name in _CONTROLLER_NAMES)):
            continue
        target = destination / child.name
        if child.is_symlink():
            target.symlink_to(os.readlink(child))
        elif child.is_dir():
            _copy_tree(child, target, ignore_git=ignore_git, exclude_controller=exclude_controller)
        elif child.is_file():
            # Not copy2: it sets the old read time too, and macOS deletes such files from its temporary folder every night (#929).
            shutil.copy(child, target, follow_symlinks=False)
            source_stat = child.stat()
            # Keep the metadata copy2 preserves without restoring its stale access time.
            shutil._copyxattr(child, target, follow_symlinks=False)
            os.utime(target, ns=(time.time_ns(), source_stat.st_mtime_ns))
            if hasattr(os, "chflags") and hasattr(source_stat, "st_flags"):
                try:
                    os.chflags(target, source_stat.st_flags)
                except OSError as error:
                    if error.errno not in (errno.EOPNOTSUPP, errno.ENOTSUP):
                        raise
        else:
            raise WorkerIsolationError(f"unsupported special file in worker input: {child}")


def _git_root(source: Path) -> tuple[Path, Path] | None:
    result = _run(["git", "-C", str(source), "rev-parse", "--show-toplevel"], check=False)
    if result.returncode:
        return None
    root = Path(result.stdout.decode().strip()).resolve()
    try:
        relative = source.resolve().relative_to(root)
    except ValueError as exc:
        raise WorkerIsolationError("workspace escaped its Git repository") from exc
    return root, relative


def _checkpoint_module():
    try:
        import shared_checkpoint
    except ImportError:
        from chain import shared_checkpoint

        return shared_checkpoint
    return shared_checkpoint


def _git_paths(root: Path, *args: str) -> tuple[str, ...]:
    raw = _run(["git", "-C", str(root), *args]).stdout
    try:
        return tuple(path.decode("utf-8") for path in raw.split(b"\0") if path)
    except UnicodeDecodeError as exc:
        raise WorkerIsolationError("worker workspace contains a non-UTF-8 Git path") from exc


def _literal_path(path: str) -> str:
    return f":(literal){path}"


def _validate_symlink_resolution(root: Path, relative: str) -> None:
    path = root / relative
    try:
        resolved = path.resolve(strict=False)
        resolved.relative_to(root.resolve())
    except (OSError, ValueError) as exc:
        raise WorkerIsolationError(f"workspace symlink escapes its Git root: {relative}") from exc


def _git_index_path(root: Path) -> Path:
    index = Path(_git(root, "rev-parse", "--git-path", "index"))
    return index if index.is_absolute() else root / index


def _file_state(root: Path, relative: str) -> tuple[object, ...] | None:
    path = root / relative
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        target = os.readlink(path)
        _checkpoint_module()._check_symlink(relative, target.encode("utf-8"))
        _validate_symlink_resolution(root, relative)
        return ("symlink", target)
    if not stat.S_ISREG(info.st_mode):
        return ("special", stat.S_IFMT(info.st_mode), info.st_size)
    return (
        "file",
        stat.S_IMODE(info.st_mode),
        info.st_size,
        _file_digest(path),
    )


def _workspace_state_fingerprint(
    root: Path,
    allow_untracked: Iterable[str],
    exclusions: Iterable[str],
) -> tuple[object, ...]:
    checkpoint = _checkpoint_module()
    effective_exclusions = tuple(checkpoint.DEFAULT_EXCLUSIONS) + tuple(exclusions)
    head = _git(root, "rev-parse", "--verify", "HEAD")
    index_state = hashlib.sha256(
        _run(["git", "-C", str(root), "ls-files", "--stage", "-z"]).stdout
    ).digest()
    worktree_state = hashlib.sha256(
        _run(["git", "-C", str(root), "diff", "--binary", "--no-ext-diff", "--no-renames", "HEAD"]).stdout
    ).digest()
    allowlisted, _ignored = checkpoint._allowed_untracked(
        root, root, allow_untracked, effective_exclusions
    )
    untracked_states = tuple(
        (relative, _file_state(root, relative)) for relative in sorted(allowlisted)
    )
    return head, index_state, worktree_state, tuple(allowlisted), untracked_states


def _copy_allowed_workspace_file(
    source_root: Path,
    destination_root: Path,
    relative: str,
    *,
    max_file_bytes: int,
) -> int:
    checkpoint = _checkpoint_module()
    source, destination = source_root / relative, destination_root / relative
    parent = source_root
    for part in relative.split("/")[:-1]:
        parent /= part
        if parent.is_symlink():
            raise WorkerIsolationError(f"allowlisted workspace path has a symlink parent: {relative}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target = os.readlink(source)
        try:
            checkpoint._check_symlink(relative, target.encode("utf-8"))
            _validate_symlink_resolution(source_root, relative)
        except Exception as exc:
            raise WorkerIsolationError(f"allowlisted workspace symlink is unsafe: {relative}") from exc
        if destination.exists() or destination.is_symlink():
            if destination.is_dir() and not destination.is_symlink():
                raise WorkerIsolationError(f"allowlisted workspace destination conflicts with a directory: {relative}")
            destination.unlink()
        destination.symlink_to(target)
        return len(target.encode("utf-8"))
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(source, flags)
    except OSError as exc:
        raise WorkerIsolationError(f"cannot safely read allowlisted workspace file: {relative}") from exc
    try:
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise WorkerIsolationError(f"allowlisted workspace entry is not a regular file: {relative}")
            if info.st_size > max_file_bytes:
                raise WorkerIsolationError(f"allowlisted workspace file exceeds {max_file_bytes} bytes: {relative}")
            data = stream.read(max_file_bytes + 1)
            if len(data) != info.st_size or len(data) > max_file_bytes:
                raise WorkerIsolationError(f"allowlisted workspace file changed while copied: {relative}")
            try:
                checkpoint._check_content(
                    relative,
                    "100755" if info.st_mode & stat.S_IXUSR else "100644",
                    data,
                    max_file_bytes,
                )
            except Exception as exc:
                raise WorkerIsolationError(f"allowlisted workspace file is unsafe: {relative}") from exc
            if destination.exists() or destination.is_symlink():
                if destination.is_dir() and not destination.is_symlink():
                    raise WorkerIsolationError(f"allowlisted workspace destination conflicts with a directory: {relative}")
                destination.unlink()
            destination.write_bytes(data)
            destination.chmod(stat.S_IMODE(info.st_mode))
            return len(data)
    finally:
        os.close(descriptor)


def _workspace_tree_oids(
    root: Path,
    allowlisted: Iterable[str],
    ignored: Iterable[str],
) -> tuple[str, str]:
    staged_tree = _git(root, "write-tree")
    with tempfile.TemporaryDirectory(prefix="pr-chain-worker-index-") as temporary:
        working_index = Path(temporary) / "working.index"
        live_index = _git_index_path(root)
        if live_index.exists():
            shutil.copy2(live_index, working_index)
        else:
            raise WorkerIsolationError("private worker repository has no Git index")
        env = {"GIT_INDEX_FILE": str(working_index)}
        _git(root, "add", "-u", env=env)
        ignored_paths = set(ignored)
        for relative in allowlisted:
            _git(
                root,
                "add",
                *( ["-f"] if relative in ignored_paths else [] ),
                "--",
                _literal_path(relative),
                env=env,
            )
        working_tree = _git(root, "write-tree", env=env)
    return staged_tree, working_tree


def _validate_workspace_trees(
    root: Path,
    base_oid: str,
    allowlisted: Iterable[str],
    ignored: Iterable[str],
    exclusions: Iterable[str],
    *,
    max_file_bytes: int,
    max_total_bytes: int,
) -> tuple[int, int, int]:
    checkpoint = _checkpoint_module()
    staged_tree, working_tree = _workspace_tree_oids(root, allowlisted, ignored)
    return checkpoint._tree_inventory(
        root,
        base_oid,
        (staged_tree, working_tree),
        exclusions=exclusions,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )


def _hold_folder(folder: Path):
    """Mark a worker folder as in use until the returned handle closes, also when this process is killed."""
    handle = (folder / "lock.new").open("wb")
    try:
        fcntl.flock(handle, fcntl.LOCK_SH)  # shared: the container supervisor holds it too
        os.rename(folder / "lock.new", folder / "lock")  # a sweep never sees a lock that nobody holds yet
    except BaseException:
        handle.close()
        raise
    return handle


def _legacy_worker_active(folder: Path) -> bool:
    """Keep a lockless legacy folder while a process still has it as its working directory."""
    try:
        folder = folder.resolve()
    except OSError:
        return True
    if sys.platform == "linux":
        try:
            for process in Path("/proc").iterdir():
                if not process.name.isdecimal():
                    continue
                try:
                    cwd = Path(os.readlink(process / "cwd"))
                except OSError:
                    continue
                if cwd == folder or folder in cwd.parents:
                    return True
        except OSError:
            return True
        return False
    if sys.platform == "darwin":
        lsof = shutil.which("lsof")
        if lsof is None:
            return True
        try:
            result = subprocess.run(
                [lsof, "-n", "-F0n", "-a", "-u", str(os.getuid()), "-d", "cwd"],
                capture_output=True, text=True, encoding="utf-8", errors="surrogateescape", timeout=config.tune("worker_scan_timeout_seconds"),
            )
        except (OSError, subprocess.TimeoutExpired):
            return True
        if result.returncode != 0:
            return True
        for field in result.stdout.split("\0"):
            if field.startswith("n"):
                cwd = Path(field[1:])
                if cwd == folder or folder in cwd.parents:
                    return True
        return False
    return True


def _worker_container_mounts():
    """Return Docker container IDs and bind-mount sources when the local CLI answers."""
    runtime = shutil.which("docker")
    if runtime is None:
        return None
    env = _docker_runtime_environment(runtime)
    host_override = env.get("DOCKER_HOST")
    selected_context = env.get("DOCKER_CONTEXT")
    if host_override is not None:
        try:
            _local_docker_socket(host_override)
        except WorkerIsolationError:
            return None
    if selected_context is not None:
        if (not selected_context or selected_context.startswith("-")
                or any(character.isspace() for character in selected_context)):
            return None
        context_args = [selected_context]
    elif host_override is None:
        context_args = []
    else:
        context_args = None
    if context_args is None:
        host = host_override
    else:
        context_env = dict(env)
        context_env.pop("DOCKER_HOST", None)
        context_env.pop("DOCKER_CONTEXT", None)
        try:
            inspected_context = subprocess.run(
                [runtime, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", *context_args],
                env=context_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=_WORKER_DOCKER_CLEANUP_TIMEOUT, check=False, encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        host = inspected_context.stdout.strip() if inspected_context.returncode == 0 else ""
    if not host:
        return None
    try:
        _local_docker_socket(host)
    except WorkerIsolationError:
        return None
    env.pop("DOCKER_CONTEXT", None)
    env["DOCKER_HOST"] = host
    try:
        listed = subprocess.run(
            [runtime, "ps", "-aq"], env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=_WORKER_DOCKER_CLEANUP_TIMEOUT, check=False,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if listed.returncode:
        return None

    # Docker Desktop shows /Users/x as /host_mnt/Users/x. Where that folder really exists, the name is a real path.
    desktop = "" if os.path.isdir("/host_mnt") else "/host_mnt"
    containers = []
    container_ids = [container_id.strip() for container_id in listed.stdout.splitlines() if container_id.strip()]
    for start in range(0, len(container_ids), 128):
        batch = container_ids[start:start + 128]
        try:
            inspected = subprocess.run(
                [runtime, "inspect", "--format", "{{.Id}}\t{{json .Mounts}}", *batch],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=_WORKER_DOCKER_CLEANUP_TIMEOUT, check=False, encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        # Docker fails when one of them has just been removed, and still prints all the others.
        for line in inspected.stdout.splitlines():
            container_id, separator, mounts_json = line.partition("\t")
            if not container_id or not separator:
                continue
            try:
                mounts = json.loads(mounts_json)
            except (TypeError, ValueError):
                continue
            if not isinstance(mounts, list):
                continue
            sources = []
            for mount in mounts:
                if not (isinstance(mount, dict) and mount.get("Type") == "bind"
                        and isinstance(mount.get("Source"), str)):
                    continue
                source = mount["Source"]
                if desktop and source.startswith(f"{desktop}/"):
                    source = source[len(desktop):]
                sources.append(source)
            if sources:
                containers.append((container_id, sources))
    return runtime, env, containers


def _path_is_within(source: str, folder: Path) -> bool:
    try:
        path = Path(source)
        root = folder.resolve(strict=False)
        if not path.is_absolute():
            return False
        path = path.resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    return path == root or root in path.parents


def _worker_root_from_source(source: str, parent: Path) -> Path | None:
    try:
        path = Path(source)
        if not path.is_absolute():
            return None
        path = path.resolve(strict=False)
        parent = parent.resolve(strict=False)
    except (OSError, RuntimeError):
        return None
    root = path
    while root != root.parent:
        if root.parent == parent and root.name.startswith("pr-chain-worker-"):
            return root
        root = root.parent
    return None


def _remove_worker_container(runtime: str, env: Mapping[str, str], container_id: str) -> bool:
    """Remove one container. False: Docker gave no answer, so do not ask it again now."""
    answered = True
    try:
        result = subprocess.run(
            [runtime, "rm", "-f", container_id], env=dict(env), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=_WORKER_DOCKER_CLEANUP_TIMEOUT, check=False,
        )
        status = "removed" if result.returncode == 0 else "removal failed"
    except (OSError, subprocess.TimeoutExpired):
        status, answered = "removal failed", False
    try:
        print(f"worker container {container_id}: {status}", file=sys.stderr)
    except (OSError, ValueError):
        pass
    return answered


def _remove_worker_containers(folder: Path, result) -> None:
    if result is None:
        return
    runtime, env, containers = result
    for container_id, sources in list(containers):
        if any(_path_is_within(source, folder) for source in sources):
            if not _remove_worker_container(runtime, env, container_id):
                containers.clear()  # the next startup sweep finds them by their missing folder
                return
            containers.remove((container_id, sources))


def _sweep_orphaned_worker_containers(parent: Path, result) -> None:
    if result is None:
        return
    runtime, env, containers = result
    for container_id, sources in list(containers):
        roots = (_worker_root_from_source(source, parent) for source in sources)
        orphaned = False
        for root in roots:
            if root is None:
                continue
            try:
                root.stat()
            except FileNotFoundError:
                orphaned = True
                break
            except OSError:
                continue
        if orphaned:
            if not _remove_worker_container(runtime, env, container_id):
                containers.clear()  # the next startup sweep finds them by their missing folder
                return
            containers.remove((container_id, sources))


def _sweep_dead_workers(parent: Path) -> None:
    """Remove worker folders whose process is gone. A killed process never removes its own (#659).

    A folder without a lock is still being made, or an older version made it: it goes after a day without a change inside.
    """
    container_mounts = _worker_container_mounts()
    _sweep_orphaned_worker_containers(parent, container_mounts)
    for old in parent.glob("pr-chain-worker-*"):
        try:
            info = old.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            try:
                handle = (old / "lock").open("rb")
            except FileNotFoundError:
                latest_change = info.st_mtime
                pending = [old]
                while pending and time.time() - latest_change > config.tune("stale_work_hours") * 3600:
                    directory = pending.pop()
                    for entry in directory.iterdir():
                        entry_info = entry.lstat()
                        latest_change = max(latest_change, entry_info.st_mtime)
                        if stat.S_ISDIR(entry_info.st_mode):
                            pending.append(entry)
                if (time.time() - latest_change > config.tune("stale_work_hours") * 3600
                        and not _legacy_worker_active(old)):
                    _remove_worker_containers(old, container_mounts)
                    shutil.rmtree(old, ignore_errors=True)
                continue
            with handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _remove_worker_containers(old, container_mounts)
                shutil.rmtree(old, ignore_errors=True)
        except OSError:  # held by a live worker, or another sweep got there first
            continue


def _copy_dependencies(installed: Path, workspace: Path, relative: Path, copies: Path, worker: Path):
    """Give a worker checkout its own copy of an installed dependency folder. Return the copy and its held lock, which
    ``close`` releases, or None when nothing is installed.

    The copy lives in ``copies``, beside the shared install, so a copy-on-write filesystem stores it almost for free and
    it does not fill a memory-backed temp folder. Links into the shared install are not enough: `npm ci` empties a linked
    package folder through the link (#631).
    """
    link = workspace / relative
    if not installed.is_dir() or not link.parent.is_dir() or link.exists() or link.is_symlink():
        return None
    copies.mkdir(parents=True, exist_ok=True)
    _sweep_dead_workers(copies)
    private = copies / worker.name
    try:
        private.mkdir()
        lock = _hold_folder(private)
        installed.resolve().copy(private / "node_modules", follow_symlinks=False, preserve_metadata=True)
        exclude = workspace / ".git" / "info" / "exclude"
        if exclude.parent.parent.is_dir():  # `node_modules/` in .gitignore does not match a link
            exclude.parent.mkdir(exist_ok=True)
            with exclude.open("a", encoding="utf-8") as handle:
                handle.write(f"\n/{relative.as_posix()}\n")
        link.symlink_to(private / "node_modules")
    except BaseException:
        shutil.rmtree(private, ignore_errors=True)
        raise
    return private, lock


def _private_git_copy(
    source: Path,
    destination: Path,
    *,
    allow_untracked: Iterable[str] = (),
    exclusions: Iterable[str] = (),
    max_file_bytes: int = 8 * 1024 * 1024,
    max_total_bytes: int = 64 * 1024 * 1024,
) -> tuple[Path, str, Path, tuple[str, ...]] | None:
    info = _git_root(source)
    if info is None:
        _copy_tree(source, destination, ignore_git=True)
        return None
    root, subdir = info
    checkpoint = _checkpoint_module()
    effective_exclusions = tuple(checkpoint.DEFAULT_EXCLUSIONS) + tuple(exclusions)
    if max_file_bytes < 1 or max_total_bytes < max_file_bytes:
        raise WorkerIsolationError("invalid shared worker workspace file-size policy")
    if _git(root, "ls-files", "-u", "-z"):
        raise WorkerIsolationError("shared worker cannot copy a workspace with unresolved Git index entries")
    head = _git(root, "rev-parse", "--verify", "HEAD")
    baseline = _workspace_state_fingerprint(root, allow_untracked, exclusions)
    base_tree = _git(root, "rev-parse", f"{head}^{{tree}}")
    private_paths = [
        path
        for path in checkpoint._tree_entries(root, base_tree)
        if checkpoint._is_private_path(path) or _is_secret_file(path)
    ]
    if private_paths:
        raise WorkerIsolationError(
            "shared worker refused a Git base tree containing private paths: "
            + ", ".join(private_paths[:3])
        )
    changed_paths = set(_git_paths(root, "diff", "--no-renames", "--name-only", "-z", "HEAD"))
    safe_changed = tuple(sorted(
        path for path in changed_paths
        if not checkpoint._is_private_path(path) and not checkpoint._excluded(path, effective_exclusions)
    ))
    allowlisted, ignored = checkpoint._allowed_untracked(
        root, root, allow_untracked, effective_exclusions
    )
    destination.mkdir(parents=True, exist_ok=True)
    _run(["git", "init", "--quiet", str(destination)])
    _git(destination, "config", "user.name", "PR Chain Worker")
    _git(destination, "config", "user.email", "worker@example.invalid")
    _git(destination, "config", "core.autocrlf", "false")
    _run(["git", "-C", str(destination), "fetch", "--no-tags", "--quiet", str(root), head])
    _git(destination, "checkout", "--quiet", "--detach", "FETCH_HEAD")
    # Reconstruct the index first, then the working tree. This preserves staged
    # and unstaged state separately without ever replacing the host's live index.
    pathspecs = [_literal_path(path) for path in safe_changed]
    if pathspecs:
        staged = _run([
            "git", "-C", str(root), "diff", "--cached", "--binary", "HEAD", "--", *pathspecs
        ]).stdout
        if staged:
            _run(["git", "-C", str(destination), "apply", "--index", "--binary", "-"], data=staged)
        unstaged = _run(["git", "-C", str(root), "diff", "--binary", "--", *pathspecs]).stdout
        if unstaged:
            _run(["git", "-C", str(destination), "apply", "--binary", "-"], data=unstaged)
    total = 0
    for relative in allowlisted:
        total += _copy_allowed_workspace_file(
            root, destination, relative, max_file_bytes=max_file_bytes
        )
        if total > max_total_bytes:
            raise WorkerIsolationError(f"allowlisted workspace exceeds {max_total_bytes} bytes")
    try:
        _validate_workspace_trees(
            destination,
            head,
            allowlisted,
            ignored,
            effective_exclusions,
            max_file_bytes=max_file_bytes,
            max_total_bytes=max_total_bytes,
        )
    except Exception as exc:
        if isinstance(exc, WorkerIsolationError):
            raise
        raise WorkerIsolationError(f"shared worker workspace failed checkpoint policy: {exc}") from exc
    if _workspace_state_fingerprint(root, allow_untracked, exclusions) != baseline:
        raise WorkerIsolationError("source workspace changed while its private worker copy was made")
    return destination, head, subdir, tuple(allowlisted)


def _validate_worker_commit_history(
    root: Path,
    base_oid: str,
    head_oid: str,
    exclusions: Iterable[str],
    *,
    max_file_bytes: int,
    merge_head: str | None = None,
) -> set[str]:
    checkpoint = _checkpoint_module()
    touched: set[str] = set()
    effective_exclusions = tuple(checkpoint.DEFAULT_EXCLUSIONS) + tuple(exclusions)
    revisions = [f"{base_oid}..{head_oid}"]
    starting_entries = {}
    if merge_head is not None:
        revisions.append(f"^{merge_head}")
        starting_entries = checkpoint._tree_entries(root, base_oid)
    commits = _git(root, "rev-list", "--reverse", *revisions).splitlines()
    for commit in commits:
        parent_row = _git(root, "rev-list", "--parents", "-n", "1", commit).split()
        parents = parent_row[1:]
        if not parents:
            raise WorkerIsolationError("worker history contains an unexpected root commit")
        current_tree = _git(root, "rev-parse", f"{commit}^{{tree}}")
        current_entries = checkpoint._tree_entries(root, current_tree)
        changed: set[str] = set()
        for parent in parents:
            parent_changes = _git_paths(
                root,
                "diff-tree",
                "--no-commit-id",
                "--no-renames",
                "--name-only",
                "-r",
                "-z",
                parent,
                commit,
            )
            if len(parents) > 1 and parent == merge_head:
                # The pinned parent's diff also lists content from the starting PR tree.
                # Diffs against the other parents still cover worker edits to that content.
                parent_changes = tuple(
                    path for path in parent_changes
                    if current_entries.get(path) != starting_entries.get(path)
                )
            changed.update(parent_changes)
        for relative in changed:
            try:
                checkpoint._safe_relative(relative)
            except Exception as exc:
                raise WorkerIsolationError(f"worker commit contains an unsafe path: {relative!r}") from exc
            if checkpoint._is_private_path(relative) or _is_secret_file(relative):
                raise WorkerIsolationError(f"worker commit changes a private path: {relative}")
            if checkpoint._excluded(relative, effective_exclusions):
                raise WorkerIsolationError(f"worker commit changes an excluded path: {relative}")
            entry = current_entries.get(relative)
            if entry is not None:
                mode, object_type, oid = entry
                if object_type != "blob" or mode == "160000":
                    raise WorkerIsolationError(f"worker commit contains unsupported Git data: {relative}")
                size = int(_git(root, "cat-file", "-s", oid))
                if size > max_file_bytes:
                    raise WorkerIsolationError(f"worker committed a file over {max_file_bytes} bytes: {relative}")
                data = _run(["git", "-C", str(root), "cat-file", "blob", oid]).stdout
                # Secret-like strings already in a parent's copy are not the worker's (#517).
                # Keep parent blobs separate so matches cannot span their boundary.
                before = b"\0".join(
                    _run(["git", "-C", str(root), "cat-file", "blob", f"{parent}:{relative}"]).stdout
                    for parent in parents
                    if checkpoint._secret_matches(data)
                    and _git(root, "cat-file", "-t", f"{parent}:{relative}", check=False) == "blob"
                    and int(_git(root, "cat-file", "-s", f"{parent}:{relative}")) <= max_file_bytes
                )
                try:
                    checkpoint._check_content(relative, mode, data, max_file_bytes, before)
                except Exception as exc:
                    raise WorkerIsolationError(f"worker committed unsafe content at {relative}") from exc
            touched.add(relative)
    return touched


def _paths_overlap(left: str, right: str) -> bool:
    return (
        left == right
        or left.startswith(right.rstrip("/") + "/")
        or right.startswith(left.rstrip("/") + "/")
    )


def _host_untracked_paths(root: Path) -> set[str]:
    return set(_git_paths(
        root,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "-z",
    ))


def _remove_workspace_file(root: Path, relative: str) -> None:
    target = root / relative
    parent = root
    for part in relative.split("/")[:-1]:
        parent /= part
        if parent.is_symlink():
            raise WorkerIsolationError(f"refusing to remove recovered path through a symlink: {relative}")
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.exists():
        raise WorkerIsolationError(f"recovered untracked path became a directory: {relative}")
    parent = target.parent
    while parent != root:
        if parent.is_symlink():
            raise WorkerIsolationError(f"refusing to remove recovered path through a symlink: {relative}")
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _install_workspace_file(
    source_root: Path,
    destination_root: Path,
    relative: str,
    *,
    max_file_bytes: int,
) -> None:
    destination = destination_root / relative
    parent = destination_root
    for part in relative.split("/")[:-1]:
        parent /= part
        if parent.is_symlink():
            raise WorkerIsolationError(f"refusing to sync a recovered file through a symlink: {relative}")
        if parent.exists() and not parent.is_dir():
            raise WorkerIsolationError(f"recovered file destination conflicts with a file: {relative}")
    if destination.exists() and destination.is_dir() and not destination.is_symlink():
        raise WorkerIsolationError(f"recovered file destination conflicts with a directory: {relative}")
    _copy_allowed_workspace_file(
        source_root,
        destination_root,
        relative,
        max_file_bytes=max_file_bytes,
    )


def _require_bwrap() -> str:
    if sys.platform != "linux" or not Path("/proc/sys/kernel").exists():
        raise WorkerIsolationError("shared workers require Linux with bubblewrap; this platform cannot isolate worker credentials")
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise WorkerIsolationError("shared workers require bubblewrap (`bwrap`); install it or use a supported isolated runner")
    probe = subprocess.run([bwrap, "--unshare-user", "--unshare-pid", "--die-with-parent",
                            *_bwrap_system_root_args(),
                            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--",
                            "/usr/bin/true"],
                            stdin=subprocess.DEVNULL, capture_output=True,
                           env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}, check=False)
    if probe.returncode:
        detail = probe.stderr.decode("utf-8", "replace").strip()[-300:]
        raise WorkerIsolationError(f"bubblewrap is installed but user/pid namespaces are unavailable: {detail}")
    return bwrap


def _bwrap_system_root_args(root: Path = Path("/")) -> list[str]:
    """Mount system executables and libraries while preserving distro loader paths."""
    return [
        "--ro-bind", str(root / "usr"), "/usr",
        "--symlink", "usr/bin", "/bin",
        "--ro-bind-try", str(root / "lib"), "/lib",
        "--ro-bind-try", str(root / "lib64"), "/lib64",
    ]


def _safe_environment(environment: Mapping[str, str] | None,
                      model_credentials: Iterable[str] = ()) -> dict[str, str]:
    source = dict(os.environ if environment is None else environment)
    clean = {name: value for name, value in source.items() if name in _SAFE_ENV}
    selected = set(model_credentials)
    if selected - _MODEL_AUTH_ENV:
        raise WorkerIsolationError("only explicitly named model credential variables may enter a shared worker")
    for name in selected:
        if name in source:
            clean[name] = source[name]
    for name, value in source.items():
        upper = name.upper()
        if name in _SECRET_NAMES or upper.startswith((
            "GH_", "GITHUB_", "PR_CHAIN_", "KIT_", "CODEX_", "DOCKER_", "CONTAINER_", "PODMAN_",
        )):
            continue
        if upper.endswith(_SECRET_SUFFIXES):
            continue
        # Do not carry executable search paths, interpreter startup options,
        # user config roots or arbitrary inherited application settings.
        if name in {"PATH", "HOME", "USER", "LOGNAME", "PWD", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR",
                    "BASH_ENV", "ENV", "PYTHONPATH", "PYTHONHOME", "NODE_OPTIONS", "RUBYOPT"}:
            continue
        if name.startswith(("LC_", "LANG")) and name not in clean:
            clean[name] = value
    clean.update({
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/home/worker",
        "USER": "worker",
        "LOGNAME": "worker",
        "TMPDIR": "/tmp",
        "XDG_CACHE_HOME": "/home/worker/.cache",
        "XDG_CONFIG_HOME": "/home/worker/.config",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "GH_CONFIG_DIR": "/home/worker/.config/gh",
    })
    return clean


def _safe_relative(value: str | os.PathLike[str]) -> Path:
    path = Path(value)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise WorkerIsolationError(f"sync-back path must be a safe relative path: {value}")
    return path


def _assert_no_symlink_components(path: Path, root: Path) -> None:
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise WorkerIsolationError(f"worker sync path escaped its root: {path}") from exc
    cursor = root
    if cursor.is_symlink():
        raise WorkerIsolationError(f"worker sync root is a symlink: {cursor}")
    for part in relative.parts:
        cursor /= part
        if cursor.is_symlink():
            raise WorkerIsolationError(f"refusing to follow a symlink during worker sync: {cursor}")


def _sync_one(source: Path, destination: Path, *, overwrite: bool, destination_root: Path) -> None:
    if source.is_symlink():
        raise WorkerIsolationError(f"refusing to sync a worker symlink: {source}")
    _assert_no_symlink_components(destination, destination_root)
    if source.is_dir():
        destination.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            _sync_one(child, destination / child.name, overwrite=overwrite, destination_root=destination_root)
        return
    if not source.is_file():
        raise WorkerIsolationError(f"refusing to sync a special worker output: {source}")
    if destination.is_symlink():
        raise WorkerIsolationError(f"refusing to follow a host symlink during worker sync: {destination}")
    if destination.exists() and not overwrite:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination, follow_symlinks=False)


@dataclass(frozen=True, slots=True)
class _Mount:
    original: Path
    copied: Path
    target: str
    writable: bool
    alias: Path | None = None


class IsolatedCommand:
    """Prepared command plus its private copied filesystems.

    The caller owns the object and must call ``close()``. ``sync_back`` is an
    explicit allowlist and never removes host files. Git workspace results
    should be imported by the controller through its publisher path.
    """

    def __init__(self, command: Sequence[str], workspace: str | os.PathLike[str],
                 env: Mapping[str, str] | None = None, *, writable_paths: Iterable[str | os.PathLike[str]] = (),
                 read_only_paths: Iterable[str | os.PathLike[str]] = (),
                 cwd: str | os.PathLike[str] | None = None, workspace_writable: bool = False,
                 network: bool = True, model_credentials: Iterable[str] = (),
                 allow_untracked: Iterable[str] = (), exclusions: Iterable[str] = (),
                 max_file_bytes: int = 8 * 1024 * 1024, max_total_bytes: int = 64 * 1024 * 1024,
                 backend: str = "bwrap", dependency_dir: str | None = None,
                 dependency_copies: str | os.PathLike[str] | None = None):
        if backend not in ("bwrap", "container", "host"):
            raise WorkerIsolationError(f"unsupported shared worker backend: {backend!r}")
        self.backend = backend
        self.bwrap = _require_bwrap() if backend == "bwrap" else None
        _sweep_dead_workers(Path(tempfile.gettempdir()))
        self.root = Path(tempfile.mkdtemp(prefix="pr-chain-worker-"))
        try:
            self._root_lock = _hold_folder(self.root)
        except BaseException:
            shutil.rmtree(self.root, ignore_errors=True)
            raise
        os.chmod(self.root, 0o700)
        self._closed = False
        self.dependency_copy = None
        self.mounts: list[_Mount] = []
        self.workspace_allow_untracked = tuple(allow_untracked)
        self.workspace_exclusions = tuple(exclusions)
        self.workspace_max_file_bytes = int(max_file_bytes)
        self.workspace_max_total_bytes = int(max_total_bytes)
        self.workspace_untracked_baseline: tuple[str, ...] = ()
        self.workspace_source_fingerprint = None
        raw_workspace = Path(workspace).expanduser()
        workspace_input = raw_workspace.resolve()
        if raw_workspace.is_symlink() or not workspace_input.is_dir():
            self.close()
            raise WorkerIsolationError(f"worker workspace is not a real directory: {workspace_input}")
        workspace_info = _git_root(workspace_input)
        self.workspace_original = workspace_info[0] if workspace_info else workspace_input
        self.workspace_subdir = workspace_info[1] if workspace_info else Path()
        work_copy = self.root / "workspace"
        try:
            private = _private_git_copy(
                self.workspace_original,
                work_copy,
                allow_untracked=self.workspace_allow_untracked,
                exclusions=self.workspace_exclusions,
                max_file_bytes=self.workspace_max_file_bytes,
                max_total_bytes=self.workspace_max_total_bytes,
            )
            if private:
                self.workspace_untracked_baseline = private[3]
                self.workspace_source_fingerprint = _workspace_state_fingerprint(
                    self.workspace_original,
                    self.workspace_allow_untracked,
                    self.workspace_exclusions,
                )
            # Only a host worker can follow a link out of its copy. The other backends hide the host's files.
            if dependency_dir and dependency_copies and backend == "host":
                relative = _safe_relative(dependency_dir)
                self.dependency_copy = _copy_dependencies(
                    self.workspace_original / relative, work_copy, relative, Path(dependency_copies), self.root)
        except BaseException:
            self.close()
            raise
        self.workspace_head = private[1] if private else None
        self.workspace_merge_head: str | None = None
        workspace_alias = raw_workspace.absolute()
        for _part in self.workspace_subdir.parts:
            workspace_alias = workspace_alias.parent
        self.workspace_mount = _Mount(
            self.workspace_original, work_copy, "/workspace", bool(workspace_writable), workspace_alias,
        )
        self.mounts.append(self.workspace_mount)
        self.workspace_cwd = "/workspace"
        if private:
            self.workspace_cwd += ("/" + self.workspace_subdir.as_posix()) if str(self.workspace_subdir) != "." else ""
            self.workspace_git_root = work_copy
        else:
            self.workspace_git_root = None
        for i, original in enumerate(writable_paths):
            raw = Path(original).expanduser()
            path = raw.resolve()
            if raw.is_symlink() or not path.is_dir():
                self.close()
                raise WorkerIsolationError(f"writable worker input must be a real directory: {path}")
            copied = self.root / f"writable-{i}"
            _copy_tree(path, copied, ignore_git=True, exclude_controller=True)
            self.mounts.append(_Mount(path, copied, f"/writable/{i}", True, raw.absolute()))
        for i, original in enumerate(read_only_paths):
            raw = Path(original).expanduser()
            path = raw.resolve()
            if raw.is_symlink() or not path.is_dir():
                self.close()
                raise WorkerIsolationError(f"read-only worker input must be a real directory: {path}")
            copied = self.root / f"read-only-{i}"
            _copy_tree(path, copied, ignore_git=True, exclude_controller=True)
            self.mounts.append(_Mount(path, copied, f"/readonly/{i}", False, raw.absolute()))
        if backend == "host":
            self.mounts = [_Mount(m.original, m.copied, str(m.copied), m.writable, m.alias) for m in self.mounts]
            self.workspace_cwd = self.rewrite_path(workspace_input)
        self._inside_cwd = self.rewrite_path(Path(cwd).expanduser().resolve()) if cwd is not None else self.workspace_cwd
        if self._inside_cwd is None:
            self.close()
            raise WorkerIsolationError("worker cwd must be inside an explicitly mounted path")
        # The caller launches bubblewrap from an existing host directory; the
        # namespace working directory is set separately in the bwrap argv.
        self.cwd = self._inside_cwd if backend == "host" else str(self.root)
        # Host mode receives the environment already filtered by stage_env.
        worker_env = dict(env or {}) if backend == "host" else _safe_environment(
            env, model_credentials=model_credentials,
        )
        self.env = {name: self.rewrite(value) for name, value in worker_env.items()}
        argv = [str(item) for item in command]
        self.command = [self.rewrite(item) for item in argv]
        self.argv = self._bwrap_argv(self.command, network=network) if backend == "bwrap" else self.command

    def _bwrap_argv(self, command: Sequence[str], *, network: bool) -> list[str]:
        # The launcher passes the already filtered self.env as the full process
        # environment. Keeping it out of argv keeps credentials out of ps output.
        args = [self.bwrap, "--unshare-user", "--unshare-pid", "--die-with-parent", "--new-session",
                *_bwrap_system_root_args(),
                "--dir", "/etc", "--dir", "/etc/ssl", "--dir", "/etc/ssl/certs",
                "--dir", "/etc/pki", "--dir", "/etc/pki/tls", "--dir", "/etc/pki/tls/certs",
                "--dir", "/home", "--tmpfs", "/home", "--dir", "/home/worker",
                "--dir", "/home/worker/.cache", "--dir", "/home/worker/.config",
                "--dir", "/home/worker/.config/gh", "--dir", "/root", "--tmpfs", "/root",
                "--dir", "/run", "--tmpfs", "/run", "--dir", "/var", "--tmpfs", "/var",
                "--dir", "/tmp", "--tmpfs", "/tmp", "--dev", "/dev", "--proc", "/proc",
                "--dir", "/workspace"]
        if not network:
            args.append("--unshare-net")
        # Minimal synthetic identity and DNS configuration. The host /etc is
        # never visible, and nameserver search domains are intentionally omitted.
        etc = self.root / "etc"
        etc.mkdir(exist_ok=True)
        (etc / "passwd").write_text("worker:x:65534:65534:Worker:/home/worker:/bin/sh\n", encoding="ascii")
        (etc / "group").write_text("worker:x:65534:\n", encoding="ascii")
        (etc / "nsswitch.conf").write_text("passwd: files\ngroup: files\nhosts: files dns\n", encoding="ascii")
        (etc / "hosts").write_text("127.0.0.1 localhost\n::1 localhost\n", encoding="ascii")
        resolver = Path("/etc/resolv.conf")
        try:
            lines = [line.strip() for line in resolver.read_text(errors="ignore").splitlines()
                     if line.strip().startswith("nameserver ")]
        except OSError:
            lines = []
        (etc / "resolv.conf").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="ascii")
        for name in ("passwd", "group", "nsswitch.conf", "hosts", "resolv.conf"):
            args += ["--ro-bind", str(etc / name), f"/etc/{name}"]
        ld_cache = Path("/etc/ld.so.cache")
        if ld_cache.is_file():
            args += ["--ro-bind", str(ld_cache), "/etc/ld.so.cache"]
        for certdir in (Path("/etc/ssl/certs"), Path("/etc/pki/tls/certs")):
            if certdir.is_dir() and not certdir.is_symlink():
                args += ["--ro-bind", str(certdir), str(certdir)]
        made_dirs = {"/", "/etc", "/etc/ssl", "/etc/ssl/certs", "/etc/pki", "/etc/pki/tls",
                     "/etc/pki/tls/certs", "/home", "/home/worker", "/home/worker/.cache",
                     "/home/worker/.config", "/home/worker/.config/gh", "/root", "/run", "/var", "/tmp",
                     "/workspace"}
        for mount in self.mounts:
            parent = Path(mount.target).parent
            if str(parent) not in made_dirs and str(parent) not in ("/", "."):
                args += ["--dir", str(parent)]
                made_dirs.add(str(parent))
            args += ["--bind" if mount.writable else "--ro-bind", str(mount.copied), mount.target]
        args += ["--chdir", self._inside_cwd, "--", *command]
        return args

    def rewrite_path(self, path: Path) -> str | None:
        for mount in sorted(self.mounts, key=lambda item: len(item.original.parts), reverse=True):
            try:
                relative = path.relative_to(mount.original)
            except ValueError:
                continue
            return mount.target + (("/" + relative.as_posix()) if str(relative) != "." else "")
        return None

    def sandbox_path(self, path: str | os.PathLike[str]) -> str:
        """Return the namespace path for a host path in one copied mount."""
        rewritten = self.rewrite_path(Path(path).expanduser().resolve())
        if rewritten is None:
            raise WorkerIsolationError(f"path is not inside a worker mount: {path}")
        return rewritten

    def copied_path(self, path: str | os.PathLike[str]) -> Path:
        """Return the controller-side path to the copy visible in the worker."""
        resolved = Path(path).expanduser().resolve()
        for mount in sorted(self.mounts, key=lambda item: len(item.original.parts), reverse=True):
            try:
                relative = resolved.relative_to(mount.original)
            except ValueError:
                continue
            return mount.copied / relative
        raise WorkerIsolationError(f"path is not inside a worker mount: {path}")

    @property
    def workspace_root(self) -> Path:
        """The independent Git repository path visible to the controller."""
        return self.workspace_git_root or self.workspace_mount.copied

    def prepare_conflicted_merge(self, merge_head: str) -> None:
        """Replay the controller's pending merge in the private fixer worktree."""
        root = self.workspace_git_root
        if root is None or self.workspace_head is None or not self.workspace_mount.writable:
            raise WorkerIsolationError("a conflicted merge requires a writable private Git worktree")
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", merge_head):
            raise WorkerIsolationError("worker merge requires an exact commit ID")
        _run(["git", "-C", str(root), "fetch", "--quiet", "--no-tags",
              str(self.workspace_original), merge_head])
        if _git(root, "rev-parse", "FETCH_HEAD") != merge_head:
            raise WorkerIsolationError("private merge fetched a different base revision")
        merge_base = _git(root, "merge-base", self.workspace_head, merge_head)
        checkpoint = _checkpoint_module()
        exclusions = tuple(checkpoint.DEFAULT_EXCLUSIONS) + self.workspace_exclusions
        try:
            checkpoint._tree_inventory(
                root, merge_base, (_git(root, "rev-parse", f"{merge_head}^{{tree}}"),),
                exclusions=exclusions, max_file_bytes=self.workspace_max_file_bytes,
                max_total_bytes=self.workspace_max_total_bytes,
                inherited_oid=self.workspace_head,
                content_baseline_oid=merge_head,
            )
        except checkpoint.CheckpointError as exc:
            raise WorkerIsolationError(f"private merge base failed checkpoint policy: {exc}") from exc
        result = _run(["git", "-C", str(root), "merge", "--no-edit", "--no-commit", merge_head], check=False)
        if result.returncode not in (0, 1) or _git(
            root, "rev-parse", "--verify", "-q", "MERGE_HEAD", check=False,
        ) != merge_head:
            raise WorkerIsolationError("private checkout did not start the pinned merge")
        self.workspace_merge_head = merge_head

    def sync_git_workspace(self) -> str:
        """Import a descendant commit and its exact staged, working, and allowed untracked state."""
        if not self.workspace_git_root or self.workspace_head is None:
            raise WorkerIsolationError("workspace is not an independent Git repository")
        if not self.workspace_mount.writable:
            raise WorkerIsolationError("cannot import changes from a read-only worker workspace")
        host_root = self.workspace_original
        if _git_root(host_root) is None:
            raise WorkerIsolationError("source Git worktree disappeared before worker import")
        current = _git(host_root, "rev-parse", "--verify", "HEAD")
        if current != self.workspace_head:
            raise WorkerIsolationError("source worktree HEAD changed while the isolated worker was running")
        allow_untracked = self.workspace_allow_untracked
        exclusions = self.workspace_exclusions
        max_file_bytes = self.workspace_max_file_bytes
        max_total_bytes = self.workspace_max_total_bytes
        baseline_fingerprint = self.workspace_source_fingerprint
        if baseline_fingerprint is None:
            raise WorkerIsolationError("source workspace has no launch-state proof")
        if _workspace_state_fingerprint(host_root, allow_untracked, exclusions) != baseline_fingerprint:
            raise WorkerIsolationError("source index or worktree changed while the isolated worker was running")

        worker_root = self.workspace_git_root
        worker_head = _git(worker_root, "rev-parse", "--verify", "HEAD")
        ancestry = _run(["git", "-C", str(worker_root), "merge-base", "--is-ancestor",
                         self.workspace_head, worker_head], check=False)
        if ancestry.returncode:
            raise WorkerIsolationError("worker changed to a non-descendant Git history; results were not imported")

        checkpoint = _checkpoint_module()
        effective_exclusions = tuple(checkpoint.DEFAULT_EXCLUSIONS) + tuple(exclusions)
        _validate_worker_commit_history(
            worker_root,
            self.workspace_head,
            worker_head,
            exclusions,
            max_file_bytes=max_file_bytes,
            merge_head=self.workspace_merge_head,
        )
        allowlisted, ignored = checkpoint._allowed_untracked(
            worker_root, worker_root, allow_untracked, effective_exclusions
        )
        staged_tree, working_tree = _workspace_tree_oids(worker_root, allowlisted, ignored)
        try:
            checkpoint._tree_inventory(
                worker_root,
                worker_head,
                (staged_tree, working_tree),
                exclusions=effective_exclusions,
                max_file_bytes=max_file_bytes,
                max_total_bytes=max_total_bytes,
            )
        except Exception as exc:
            raise WorkerIsolationError(f"worker workspace failed checkpoint policy: {exc}") from exc

        head_tree = _git(worker_root, "rev-parse", f"{worker_head}^{{tree}}")
        head_entries = checkpoint._tree_entries(worker_root, head_tree)
        staged_entries = checkpoint._tree_entries(worker_root, staged_tree)
        working_entries = checkpoint._tree_entries(worker_root, working_tree)
        tracked_paths = set(head_entries) | set(staged_entries) | set(working_entries)
        host_untracked = _host_untracked_paths(host_root)
        baseline_untracked = set(self.workspace_untracked_baseline)
        for host_path in host_untracked:
            for worker_path in tracked_paths:
                if _paths_overlap(host_path, worker_path) and not (
                    host_path == worker_path and host_path in baseline_untracked
                ):
                    raise WorkerIsolationError(
                        f"worker result conflicts with an untrusted host untracked path: {host_path}"
                    )

        staged_paths = set(_git_paths(worker_root, "diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD"))
        working_paths = set(_git_paths(worker_root, "diff", "--no-renames", "--name-only", "-z"))
        pathspecs = [_literal_path(path) for path in sorted(staged_paths | working_paths)]
        staged_patch = b""
        working_patch = b""
        if pathspecs:
            staged_patch = _run([
                "git", "-C", str(worker_root), "diff", "--cached", "--binary", "HEAD", "--", *pathspecs
            ]).stdout
            working_patch = _run([
                "git", "-C", str(worker_root), "diff", "--binary", "--", *pathspecs
            ]).stdout

        # All policy and conflict checks above are read-only. Only now import
        # worker history and reconstitute staged/unstaged state on the host.
        if worker_head != self.workspace_head:
            _run(["git", "-C", str(host_root), "fetch", "--quiet", "--no-tags", str(worker_root), worker_head])
            fetched = _git(host_root, "rev-parse", "FETCH_HEAD")
            if fetched != worker_head:
                raise WorkerIsolationError("worker commit import did not resolve to its exact object ID")
            _run(["git", "-C", str(host_root), "reset", "--hard", worker_head])
        else:
            _run(["git", "-C", str(host_root), "reset", "--hard", self.workspace_head])
        if staged_patch:
            _run(["git", "-C", str(host_root), "apply", "--index", "--binary", "-"], data=staged_patch)
        if working_patch:
            _run(["git", "-C", str(host_root), "apply", "--binary", "-"], data=working_patch)

        worker_index_paths = set(_git_paths(worker_root, "ls-files", "-z"))
        current_untracked = set(allowlisted)
        for relative in sorted(current_untracked):
            if relative not in worker_index_paths:
                _install_workspace_file(
                    worker_root,
                    host_root,
                    relative,
                    max_file_bytes=max_file_bytes,
                )
        for relative in sorted(baseline_untracked - current_untracked - worker_index_paths):
            _remove_workspace_file(host_root, relative)
        return worker_head

    def rewrite(self, value: str) -> str:
        replacements = {
            str(path): mount.target
            for mount in self.mounts
            for path in (mount.original, mount.alias)
            if path is not None
        }
        # Substitute only once. A copied location can itself share a prefix
        # with an original path, especially under macOS temporary directories.
        # A path ends at anything that cannot continue a file name, so trailing
        # prose punctuation (`,` `.` backtick `)`) still rewrites (#437), while
        # issue-433 never matches inside issue-4330, issue-433-x or issue-433.old1.
        sources = "|".join(re.escape(path) for path in sorted(replacements, key=len, reverse=True))
        name_char = r"[\w+@%=~-]"
        return re.sub(r"(?:" + sources + r")(?!" + name_char + r"|\." + name_char + r")",
                      lambda match: replacements[match.group()], str(value))

    def sync_back(self, *, workspace_paths: Iterable[str | os.PathLike[str]] = (),
                  writable_paths: Mapping[str | os.PathLike[str], Iterable[str | os.PathLike[str]]] | None = None,
                  overwrite: bool = False) -> None:
        """Copy only named relative outputs to host dirs; no deletion is performed."""
        if self._closed:
            raise WorkerIsolationError("worker sandbox is already closed")
        for relative in workspace_paths:
            path = _safe_relative(relative)
            source = self.workspace_mount.copied / path
            if source.exists() or source.is_symlink():
                _sync_one(source, self.workspace_mount.original / path, overwrite=overwrite,
                          destination_root=self.workspace_mount.original)
        for original, paths in (writable_paths or {}).items():
            root = Path(original).expanduser().resolve()
            mount = next((item for item in self.mounts if item.writable and item.original == root), None)
            if mount is None:
                raise WorkerIsolationError(f"no writable worker mount for {root}")
            for relative in paths:
                path = _safe_relative(relative)
                source = mount.copied / path
                if source.exists() or source.is_symlink():
                    _sync_one(source, root / path, overwrite=overwrite, destination_root=root)

    def changed_outputs(self, original: str | os.PathLike[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """List changed/new regular files, and apart from them the links, which are never followed or copied (#882)."""
        root = Path(original).expanduser().resolve()
        mount = next((item for item in self.mounts if item.writable and item.original == root), None)
        if mount is None:
            raise WorkerIsolationError(f"no writable worker mount for {root}")
        changed, links = [], []
        for path in mount.copied.rglob("*"):
            rel = path.relative_to(mount.copied)
            # pytest's own temporary tree is never a stage output (#541).
            if len(rel.parts) > 1 and rel.parts[0].startswith("pytest-of-"):
                continue
            if "node_modules" in rel.parts:  # an agent's own package install is never a stage output either
                continue
            if path.is_symlink():
                links.append(rel.as_posix())
                continue
            if not path.is_file():
                continue
            previous = root / rel
            if not previous.is_file() or previous.is_symlink() or path.stat().st_size != previous.stat().st_size:
                changed.append(rel.as_posix())
            else:
                if _file_digest(path) != _file_digest(previous):
                    changed.append(rel.as_posix())
        return tuple(sorted(changed)), tuple(sorted(links))

    @property
    def pass_fds(self) -> tuple[int, ...]:
        """Locks a host agent inherits: it outlives a killed controller and still works in these folders (#659)."""
        if self.backend != "host":  # bwrap ends its agent with the controller; the container supervisor takes the lock itself
            return ()
        copy_lock = (self.dependency_copy[1].fileno(),) if self.dependency_copy is not None else ()
        return (self._root_lock.fileno(), *copy_lock)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            container_mounts = _worker_container_mounts()
            if self.dependency_copy is not None:
                private, lock = self.dependency_copy
                _remove_worker_containers(private, container_mounts)
                shutil.rmtree(private, ignore_errors=True)
                lock.close()
            _remove_worker_containers(self.root, container_mounts)
            shutil.rmtree(self.root, ignore_errors=True)
            self._root_lock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def _file_digest(path: Path) -> bytes:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(128 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def isolated_command(command: Sequence[str], workspace: str | os.PathLike[str],
                     env: Mapping[str, str] | None = None, *,
                     writable_paths: Iterable[str | os.PathLike[str]] = (),
                     read_only_paths: Iterable[str | os.PathLike[str]] = (),
                     cwd: str | os.PathLike[str] | None = None,
                     workspace_writable: bool = False, network: bool = True,
                     model_credentials: Iterable[str] = (),
                     allow_untracked: Iterable[str] = (), exclusions: Iterable[str] = (),
                     max_file_bytes: int = 8 * 1024 * 1024,
                     max_total_bytes: int = 64 * 1024 * 1024,
                     backend: str = "bwrap", dependency_dir: str | None = None,
                     dependency_copies: str | os.PathLike[str] | None = None) -> IsolatedCommand:
    """Prepare a worker command in a minimal Linux namespace.

    All input directories are copied. The caller must explicitly select files
    or directories to return with ``sync_back`` and must always close the object.
    """
    if not command or any(not isinstance(part, (str, os.PathLike)) for part in command):
        raise TypeError("worker command must be a non-empty sequence of strings")
    return IsolatedCommand(command, workspace, env, writable_paths=writable_paths,
                           read_only_paths=read_only_paths, cwd=cwd,
                           workspace_writable=workspace_writable, network=network,
                           model_credentials=model_credentials, allow_untracked=allow_untracked,
                           exclusions=exclusions, max_file_bytes=max_file_bytes,
                           max_total_bytes=max_total_bytes, backend=backend, dependency_dir=dependency_dir,
                           dependency_copies=dependency_copies)


def _docker_runtime_environment(runtime: str) -> dict[str, str]:
    """Keep Docker's controller connection settings in the controller helper only."""
    allow = {
        "PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG",
        "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "LANG", "LC_ALL", "LC_CTYPE",
    }
    result = {key: value for key, value in os.environ.items() if key in allow}
    runtime_dir = str(Path(runtime).resolve().parent) if "/" in runtime else shutil.which(runtime)
    result["PATH"] = os.pathsep.join(filter(None, (runtime_dir, "/usr/local/bin", "/usr/bin", "/bin")))
    result.setdefault("HOME", str(Path.home()))
    return result


def _container_runtime(runtime: str) -> str:
    if not isinstance(runtime, str) or not runtime.strip():
        raise WorkerIsolationError("shared container runner requires a configured Docker runtime")
    resolved = shutil.which(runtime) if not Path(runtime).is_absolute() else runtime
    if not resolved or not Path(resolved).is_file() or Path(resolved).name != "docker":
        raise WorkerIsolationError(
            "shared container isolation currently supports the local Docker CLI; other runtimes are not verified"
        )
    return str(Path(resolved).resolve())


def _local_docker_socket(host: str) -> Path:
    """Return a present local Unix socket, rejecting every other Docker transport."""
    try:
        endpoint = urlsplit(host)
    except ValueError as exc:
        raise WorkerIsolationError(
            "shared container isolation requires a local unix-socket Docker daemon; remote Docker contexts are unsupported"
        ) from exc
    if (endpoint.scheme != "unix" or endpoint.netloc or not endpoint.path.startswith("/")
            or endpoint.query or endpoint.fragment):
        raise WorkerIsolationError(
            "shared container isolation requires a local unix-socket Docker daemon; remote Docker contexts are unsupported"
        )
    socket_path = Path(endpoint.path)
    try:
        if not stat.S_ISSOCK(socket_path.stat().st_mode):
            raise OSError("not a socket")
    except OSError as exc:
        raise WorkerIsolationError(
            "shared container isolation requires an available local Docker unix socket"
        ) from exc
    return socket_path


def _verified_container_runtime(runtime: str, image: str) -> tuple[str, dict[str, str]]:
    """Resolve one local Linux Docker endpoint and pin all later client calls to it."""
    if sys.platform not in ("linux", "darwin"):
        raise WorkerIsolationError(
            "shared container workers require macOS or Linux with a local Docker Desktop or Docker daemon"
        )
    if not isinstance(image, str) or not image.strip():
        raise WorkerIsolationError("shared container runner requires an explicit local image")

    runtime_path = _container_runtime(runtime)
    runtime_env = _docker_runtime_environment(runtime_path)
    selected_context = runtime_env.get("DOCKER_CONTEXT")
    host_override = runtime_env.get("DOCKER_HOST")
    if host_override is not None:
        # A context can take precedence over DOCKER_HOST, but reject a remote
        # value even when it is currently shadowed so it cannot become active
        # if the context selection changes.
        _local_docker_socket(host_override)
    if selected_context is not None:
        if (not selected_context or selected_context.startswith("-")
                or any(ch.isspace() for ch in selected_context)):
            raise WorkerIsolationError("shared container isolation could not verify the selected Docker context")
        context_args = [selected_context]
    elif host_override is None:
        # With no endpoint override, inspect the context selected in Docker's
        # config. A DOCKER_HOST override is already the effective endpoint.
        context_args = []
    else:
        context_args = None

    if context_args is None:
        host = host_override
    else:
        context_env = dict(runtime_env)
        context_env.pop("DOCKER_HOST", None)
        context_env.pop("DOCKER_CONTEXT", None)
        inspected = subprocess.run(
            [runtime_path, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", *context_args],
            env=context_env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, check=False,
        )
        host = inspected.stdout.strip() if inspected.returncode == 0 else ""
    if not host:
        raise WorkerIsolationError("shared container isolation could not verify the selected Docker context")
    _local_docker_socket(host)

    # Drop context selection so a later `docker run`, `stop`, or `rm` cannot
    # follow a changed context. Preserve other effective Docker config, TLS,
    # and per-host settings from the controller environment.
    runtime_env.pop("DOCKER_CONTEXT", None)
    runtime_env["DOCKER_HOST"] = host
    server = subprocess.run(
        [runtime_path, "info", "--format", "{{.OSType}}"],
        env=runtime_env, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, check=False,
    )
    if server.returncode or server.stdout.strip() != "linux":
        raise WorkerIsolationError("shared container workers require a verified Linux Docker server")
    inspected = subprocess.run(
        [runtime_path, "image", "inspect", "--format", "{{.Id}}", image],
        env=runtime_env, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, check=False,
    )
    if inspected.returncode or not inspected.stdout.strip():
        raise WorkerIsolationError(
            f"shared worker image {image!r} is not present locally; shared mode will not pull images"
        )
    return runtime_path, runtime_env


def current_runner_supported(runner_type: str = "local", *, runtime: str = "docker",
                             image: str | None = None) -> None:
    """Verify the selected shared-mode execution boundary without pulling images."""
    if runner_type in ("", "local"):
        _require_bwrap()
        return
    if runner_type == "host" and sys.platform in ("linux", "darwin"):
        return
    if runner_type == "container":
        _verified_container_runtime(runtime, image)
        return
    raise WorkerIsolationError(
        f"shared worker isolation does not support runner type {runner_type!r}; choose local Bubblewrap, trusted host mode, or a verified local Docker image"
    )


def _container_run_args(sandbox: IsolatedCommand, *, runtime: str, image: str, size: str,
                       tools: Iterable[str], network: str, name: str, parent_pid: int,
                       credential_names: Iterable[str] = (), proxy_url: str | None = None,
                       omit_env: Iterable[str] = ()) -> list[str]:
    if sandbox.backend != "container":
        raise WorkerIsolationError("Docker transport requires a container-backed isolated workspace")
    if not network or any(ch.isspace() for ch in network):
        raise WorkerIsolationError("container network must name one Docker network")
    network_name = "bridge" if network == "default" else network
    uid, gid = os.getuid(), os.getgid()
    args = [
        runtime, "run", "--rm", "--pull=never", "--init", "--name", name,
        "--label", "pr-chain.shared-worker=true", "--label", f"pr-chain.parent-pid={parent_pid}",
        "--network", network_name, "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=512",
        "--user", f"{uid}:{gid}", "--workdir", sandbox._inside_cwd,
        "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777",
        "--tmpfs", f"/home/worker:rw,nosuid,nodev,mode=700,uid={uid},gid={gid}",
        "--tmpfs", "/run:rw,nosuid,nodev,mode=755",
        "--tmpfs", "/var/run:rw,nosuid,nodev,mode=755",
    ]
    if size and size != "default":
        args.extend(("--cpus", str(size)))
    for mount in sandbox.mounts:
        suffix = ",readonly" if not mount.writable else ""
        args.extend(("--mount", f"type=bind,src={mount.copied},dst={mount.target}{suffix}"))
    credentials = set(credential_names)
    omitted = set(omit_env)
    for key, value in sorted(sandbox.env.items()):
        if key in omitted:
            continue
        if key in credentials:
            args.extend(("--env", key))
        else:
            args.extend(("--env", f"{key}={value}"))
    if proxy_url:
        args.extend(("--dns", "127.0.0.1"))
        for env_name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            args.extend(("--env", f"{env_name}={proxy_url}"))
        for env_name in ("NO_PROXY", "no_proxy"):
            args.extend(("--env", f"{env_name}="))
    command = list(sandbox.command)
    tool_checks = tuple(str(tool) for tool in tools)
    if tool_checks:
        checks = "; ".join(f"command -v {shlex.quote(tool)} >/dev/null || exit 127" for tool in tool_checks)
        command = ["sh", "-lc", f"{checks}; exec \"$@\"", "pr-chain-tools", *command]
    if not command:
        raise WorkerIsolationError("container worker command is empty")
    args.extend(("--entrypoint", command[0], image, *command[1:]))
    return args


def start_container_worker(sandbox: IsolatedCommand, *, runtime: str, image: str, size: str = "default",
                           tools: Iterable[str] = (), network: str = "bridge", timeout: float | None = ...,
                           stdout=None, stderr=None, egress_allowlist=None) -> ContainerWorkerProcess:
    """Run the private workspace in a local container with controller-death cleanup."""
    if timeout is ...:
        timeout = config.tune("container_worker_timeout_seconds")
    if __package__:
        from .container_egress import DockerEgressNetwork
    else:
        from container_egress import DockerEgressNetwork

    runtime_path, runtime_env = _verified_container_runtime(runtime, image)
    name = "pr-chain-worker-" + uuid.uuid4().hex[:24]
    parent_pid = os.getpid()
    egress = (DockerEgressNetwork(runtime_path, image, network, egress_allowlist, env=runtime_env)
              if egress_allowlist is not None else None)
    try:
        worker_network = egress.start() if egress else network
        model_environment = ({key: value for key, value in sandbox.env.items() if key in _MODEL_AUTH_ENV}
                             if egress is None else {})
        args = _container_run_args(
            sandbox, runtime=runtime_path, image=image, size=size, tools=tools,
            network=worker_network, name=name, parent_pid=parent_pid,
            credential_names=model_environment,
            proxy_url=egress.proxy_url if egress else None,
            omit_env=_MODEL_AUTH_ENV if egress else (),  # egress workers get no model credential names or values
        )
    except BaseException:
        if egress:
            egress.close(read_logs=False)
        raise
    spec = {
        "runtime": runtime_path,
        "runtime_env": runtime_env,
        "container_name": name,
        "parent_pid": parent_pid,
        "timeout": None if timeout is None else float(timeout),
        "argv": args,
        "sandbox_root": str(sandbox.root),
        "credential_names": sorted(model_environment),
        "egress_network": egress.network if egress else None,
        "egress_proxy": egress.proxy if egress else None,
    }
    spec_path = sandbox.root / f".container-run-{uuid.uuid4().hex}.json"
    descriptor = os.open(spec_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(spec, stream, sort_keys=True, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    try:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--container-supervisor", str(spec_path)],
            cwd=sandbox.root,
            env={"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                 "HOME": os.environ.get("HOME", str(Path.home())), **model_environment},
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            close_fds=True,
        )
    except BaseException:
        spec_path.unlink(missing_ok=True)
        if egress:
            egress.close(read_logs=False)
        raise
    return ContainerWorkerProcess(process, name, spec_path, egress=egress)


class ContainerWorkerProcess:
    """Popen-compatible handle for the host supervisor and its private container."""
    def __init__(self, process: subprocess.Popen, name: str, spec_path: Path, *, egress=None) -> None:
        self.process = process
        self.container_name = name
        self.spec_path = spec_path
        self.egress = egress
        self.egress_closed = False

    @property
    def pid(self) -> int:
        return self.process.pid

    @property
    def returncode(self) -> int | None:
        return self.process.returncode

    def poll(self) -> int | None:
        return self.process.poll()

    def wait(self, timeout: float | None = None) -> int:
        result = self.process.wait(timeout=timeout)
        if self.egress and not self.egress_closed:
            self.egress.close(read_logs=False)
            self.egress_closed = True
        return result

    def stop(self, *, timeout: float | None = ...) -> None:
        if timeout is ...:
            timeout = config.tune("worker_stop_timeout_seconds")
        if self.process.poll() is not None:
            return
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=3)


def _docker_stop(runtime: str, name: str, env: Mapping[str, str]) -> None:
    # A Docker command that outlives its limit is one failed cleanup step: the steps after it still run,
    # and it does not change the exit code the supervisor already decided.
    try:
        subprocess.run([runtime, "stop", "--time", "1", name], env=dict(env), stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=config.tune("container_cleanup_timeout_seconds"), check=False)
    except subprocess.TimeoutExpired:
        pass


def _docker_remove(runtime: str, name: str, env: Mapping[str, str]) -> bool:
    try:
        result = subprocess.run(
            [runtime, "rm", "-f", name], env=dict(env), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=config.tune("container_cleanup_timeout_seconds"), check=False, text=True,
        )
    except subprocess.TimeoutExpired:
        return False
    # Some Docker versions silently return zero for a missing name. Only
    # an actual removal prints the name of the container.
    return result.returncode == 0 and name in result.stdout.splitlines()


def _cleanup_egress_proxy(spec) -> None:
    proxy = spec.get("egress_proxy")
    network = spec.get("egress_network")
    if not proxy:
        return
    runtime = spec["runtime"]
    env = dict(spec["runtime_env"])
    try:
        result = subprocess.run([runtime, "logs", proxy], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=config.tune("container_logs_timeout_seconds"), check=False, text=True)
        if result.stdout:
            sys.stderr.write(result.stdout)
            sys.stderr.flush()
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        _docker_stop(runtime, proxy, env)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        _docker_remove(runtime, proxy, env)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if network:
        try:
            subprocess.run([runtime, "network", "rm", network], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=config.tune("container_cleanup_timeout_seconds"), check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _stop_container_child(child: subprocess.Popen, runtime: str, name: str, env: Mapping[str, str]) -> None:
    _docker_stop(runtime, name, env)
    if child.poll() is None:
        procs.kill_group(child.pid, signal.SIGTERM)
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            procs.kill_group(child.pid, signal.SIGKILL)
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass  # the container sweep below does not depend on reaping the Docker client
    # Docker may finish creating the named container after the CLI exits.
    # Give the daemon time to publish it before the final supervisor sweep.
    for delay in (0.1, 0.2, 0.4, 0.8, 1.6):
        if _docker_remove(runtime, name, env):
            break
        time.sleep(delay)


def _container_supervisor(spec_path: Path) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    try:  # keep the folder while this process cleans up after a dead controller; the lock ends with this process
        root_lock = (Path(spec["sandbox_root"]) / "lock").open("rb")
        fcntl.flock(root_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        pass
    parent_pid = int(spec["parent_pid"])
    parent_died = False
    stopping = False

    def mark_parent_died(_signum, _frame):
        nonlocal parent_died
        parent_died = True

    def mark_stopping(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGUSR1, mark_parent_died)
    signal.signal(signal.SIGTERM, mark_stopping)
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGUSR1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "could not install controller-death cleanup signal")
    if os.getppid() != parent_pid:
        parent_died = True

    runtime, name = spec["runtime"], spec["container_name"]
    env = dict(spec["runtime_env"])
    for key in spec.get("credential_names", ()):
        value = os.environ.get(key)
        if value is None:
            raise WorkerIsolationError(f"model credential {key} disappeared before container start")
        env[key] = value
    child = None
    result = 125
    timeout = spec.get("timeout")
    deadline = float("inf") if timeout is None else time.monotonic() + max(0.1, float(timeout))
    try:
        if not parent_died:
            child = subprocess.Popen(
                spec["argv"], cwd=spec["sandbox_root"], env=env,
                stdin=subprocess.DEVNULL, start_new_session=True,
            )
            while child.poll() is None:
                # Linux installs PR_SET_PDEATHSIG above. On macOS, observe the
                # direct controller relationship while the Docker CLI runs.
                if sys.platform == "darwin" and os.getppid() != parent_pid:
                    parent_died = True
                if parent_died or stopping or time.monotonic() >= deadline:
                    _stop_container_child(child, runtime, name, env)
                    result = 124 if not parent_died else 125
                    break
                try:
                    child.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
            else:
                result = child.returncode
        if parent_died or stopping or result != 0:
            if child is None:
                _docker_remove(runtime, name, env)
            else:
                _docker_stop(runtime, name, env)
                _docker_remove(runtime, name, env)
        else:
            # --rm handles successful exits; remove any named remnant from an
            # unusual daemon/client failure before acknowledging completion.
            _docker_remove(runtime, name, env)
        return result
    except BaseException as exc:  # noqa: BLE001 -- supervisor must clean up even on interrupts or cancellation
        try:
            print(f"container supervisor stopped on {type(exc).__name__}; exit 125", file=sys.stderr)
        except BaseException:  # noqa: BLE001 -- a broken diagnostic stream must not prevent cleanup
            pass
        if child is not None and child.poll() is None:
            _stop_container_child(child, runtime, name, env)
        else:
            _docker_remove(runtime, name, env)
        return 125
    finally:
        _cleanup_egress_proxy(spec)
        try:
            spec_path.unlink(missing_ok=True)
        except OSError:
            pass
        if parent_died:
            shutil.rmtree(spec["sandbox_root"], ignore_errors=True)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--container-supervisor":
    raise SystemExit(_container_supervisor(Path(sys.argv[2])))
