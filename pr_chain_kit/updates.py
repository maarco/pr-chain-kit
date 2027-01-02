"""Opt-in, transactional updates for an explicitly managed pr-chain installation.

Managed layout: <root>/releases/vX.Y.Z/, <root>/current (symlink), and
<root>/bin/pr-chain. Running commands resolve `current` once to an immutable
release directory, so an activation cannot change code under a live chain.
"""
from __future__ import annotations

import ast
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

from . import migrations

REPO = "maarco/pr-chain-kit"
API = f"https://api.github.com/repos/{REPO}"
TAG_RE = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
LOOP_HEARTBEAT_TTL = 180  # seconds before heartbeats require matching live process identity


def _request(url: str, timeout: float = 8) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "pr-chain-updater"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"GitHub returned HTTP {response.status}")
        return response.read(64 * 1024 * 1024 + 1)


def latest_release() -> tuple[str, bytes]:
    """Fetch one published stable release and its source archive, with bounded I/O."""
    try:
        data = json.loads(_request(f"{API}/releases/latest"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "", b""  # no published stable release is an ordinary idle state
        raise RuntimeError(f"GitHub releases API returned HTTP {exc.code}") from exc
    except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise RuntimeError(f"could not check GitHub releases (network/API error): {exc}") from exc
    tag = data.get("tag_name", "")
    if data.get("draft") or data.get("prerelease") or not TAG_RE.fullmatch(tag):
        raise RuntimeError(f"latest release has an unsupported stable version tag: {tag!r}")
    # Use GitHub's canonical archive endpoint for the fixed repository and exact release tag.
    try:
        archive = _request(f"{API}/tarball/{tag}", timeout=20)
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"could not download release {tag}: {exc}") from exc
    if len(archive) > 64 * 1024 * 1024:
        raise RuntimeError(f"release {tag} source archive exceeds 64 MiB")
    return tag, archive


def _version(root: Path) -> str:
    init = root / "__init__.py" if (root / "__init__.py").is_file() else root / "pr_chain_kit" / "__init__.py"
    tree = ast.parse(init.read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    raise RuntimeError("release is missing a literal pr_chain_kit.__version__")


def _tag_version(tag: str) -> tuple[int, int, int] | None:
    match = TAG_RE.fullmatch(tag)
    return tuple(map(int, match.groups())) if match else None


def _extract(archive: bytes, dest: Path) -> Path:
    """Extract a GitHub source tarball without links, path traversal, or special files."""
    with tarfile.open(fileobj=__import__("io").BytesIO(archive), mode="r:gz") as tf:
        members = tf.getmembers()
        if len(members) > 20000 or sum(m.size for m in members if m.isfile()) > 128 * 1024 * 1024:
            raise RuntimeError("release archive exceeds the 20,000-entry or 128 MiB expanded-size limit")
        roots = {m.name.split("/", 1)[0] for m in members if m.name}
        if len(roots) != 1:
            raise RuntimeError("release archive has an unexpected top-level layout")
        prefix = next(iter(roots)) + "/"
        for member in members:
            name = member.name
            if name == prefix[:-1] and member.isdir():
                continue  # GitHub tarballs list the top-level folder itself (#318)
            if not name.startswith(prefix) or member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                raise RuntimeError(f"release archive contains an unsafe entry: {name!r}")
            rel = name[len(prefix):]
            if not rel:
                continue
            target = (dest / rel).resolve()
            if dest.resolve() not in target.parents and target != dest.resolve():
                raise RuntimeError(f"release archive path escapes staging: {name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tf.extractfile(member)
                if source is None:
                    raise RuntimeError(f"release archive entry is unreadable: {name!r}")
                with source, target.open("xb") as out:
                    shutil.copyfileobj(source, out)
                target.chmod(member.mode & 0o755)
    return dest


def _managed_root(root: Path) -> Path:
    root = root.expanduser().absolute()
    if not (root / "current").is_symlink() or not (root / "bin" / "pr-chain").is_file():
        raise RuntimeError(f"{root} is not a managed pr-chain installation; install it with `pr-chain updates install` first")
    return root


def root_for(package_dir: Path) -> Path | None:
    """Return the stable managed root only when this module is running from its current target."""
    release = package_dir.resolve().parent
    if release.parent.name != "releases":
        return None
    root = release.parent.parent
    try:
        if (root / "current").resolve() == release and (root / "bin" / "pr-chain").is_file():
            return root
    except OSError:
        pass
    return None


def set_enabled(enabled: bool) -> None:
    """Set updates.enabled in the configuration folder's settings.json."""
    path = default_config_path()
    if path.suffix.lower() == ".json":
        from .cli import shared_config_module
        loader = shared_config_module()
        _, paths, _, _ = loader.load_manifest(path)
        target = paths["settings"]
        with Path(str(target) + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            settings = loader.read_object(target)
            updates = settings.setdefault("updates", {})
            if not isinstance(updates, dict):
                raise SystemExit(f"pr-chain: {target}: updates must be an object")
            updates["enabled"] = enabled
            loader.write_json_atomic(target, settings, indent=2, newline=True)
        return
    raise SystemExit("pr-chain: updates are switched in a configuration folder. Run `pr-chain init`, or set PR_CHAIN_CONFIG to a config.json.")


def _status_path(root: Path) -> Path:
    return root / "state" / "update-status.json"


def _request_path(root: Path) -> Path:
    return root / "state" / "upgrade-request.json"


def _loops_dir(root: Path) -> Path:
    return root / "state" / "loops"


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_status(root: Path, status: dict) -> None:
    _write_json_atomic(_status_path(root), status)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OverflowError:
        return False
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _process_identity(pid: int) -> str | None:
    """Return an OS start-time token for pid to detect PID reuse, or None when unavailable."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            tail = proc_stat.read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
            if len(tail) > 19:
                return f"proc:{tail[19]}"
        except OSError:
            return None
    try:
        proc = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "lstart="],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            token = proc.stdout.strip()
            if token:
                return f"ps:{token}"
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def default_config_path() -> Path:
    config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pr-chain"
    configured = os.environ.get("PR_CHAIN_CONFIG")
    path = Path(configured or config_dir / "config" / "config.json").expanduser()
    if not configured and not path.exists():
        legacy = config_dir / "pr-chain.toml"
        if legacy.exists():
            path = legacy
    if path.suffix.lower() == ".toml":
        manifest = path.resolve().parent / "config/config.json"
        if manifest.is_file():
            return manifest
    return path


def register_loop(
    root: Path, *, pid: int, slug: str, release: str, active_chains: int, draining: bool = False,
    pr: list[int] | None = None,
) -> None:
    """Publish this loop process's active-chain count for shared drain coordination."""
    root = _managed_root(root)
    record = {
        "pid": int(pid),
        "slug": str(slug or ""),
        "release": str(release or ""),
        "active_chains": max(0, int(active_chains)),
        "pr": sorted({number for number in (pr or ()) if type(number) is int and number > 0}),
        "draining": bool(draining),
        "updated_at": int(time.time()),
        "process_start_time": _process_identity(int(pid)),
    }
    _write_json_atomic(_loops_dir(root) / f"{int(pid)}.json", record)


def unregister_loop(root: Path, pid: int) -> None:
    """Remove a loop heartbeat record on clean exit."""
    root = _managed_root(root)
    try:
        (_loops_dir(root) / f"{int(pid)}.json").unlink()
    except FileNotFoundError:
        pass


def active_loops(root: Path, *, stale_after: int = LOOP_HEARTBEAT_TTL, now: float | None = None) -> list[dict]:
    """Return live loop records, pruning dead, unverifiably stale, or reused-PID entries."""
    root = _managed_root(root)
    ldir = _loops_dir(root)
    if not ldir.is_dir():
        return []
    current_time = time.time() if now is None else float(now)
    live: list[dict] = []
    for path in sorted(ldir.glob("*.json")):
        rec = _read_json(path)
        pid = rec.get("pid") if rec else None
        updated_at = rec.get("updated_at") if rec else None
        if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
            stale = True
        else:
            try:
                stale = (current_time - float(updated_at)) > stale_after
            except OverflowError:
                stale = True
        pid_live = _pid_alive(pid)
        recorded_start = rec.get("process_start_time") if rec else None
        live_start = (
            _process_identity(pid)
            if pid_live and isinstance(recorded_start, str) and recorded_start
            else None
        )
        same_process = bool(live_start and live_start == recorded_start)
        reused = bool(live_start and live_start != recorded_start)
        if (stale and not same_process) or reused or not pid_live:
            try:
                path.unlink()
            except OSError:
                pass
            continue
        live.append(rec)
    return live


def total_active_chains(root: Path, *, repo_slug: str | None = None) -> int:
    loops = active_loops(root)
    if repo_slug is not None:
        requested = repo_slug.casefold()
        loops = [item for item in loops if str(item.get("slug", "")).casefold() == requested]
    return sum(max(0, int(item.get("active_chains", 0))) for item in loops)


def read_upgrade_request(root: Path) -> dict | None:
    return _read_json(_request_path(_managed_root(root)))


def is_draining(root: Path, *, repo_slug: str | None = None) -> dict | None:
    """Return the active drain request when an upgrade is waiting for chains to finish, else None."""
    root = _managed_root(root)
    req = _read_json(_request_path(root))
    if not req or req.get("state") != "draining":
        return None
    requested_slug = req.get("repo_slug")
    if requested_slug and repo_slug and str(requested_slug).casefold() != repo_slug.casefold():
        return None
    installed = (root / "current").resolve().name
    if req.get("target_version") == installed:
        return None
    return req


def upgrade_waits(package_dir: Path, *, repo_slug: str | None = None) -> bool:
    """True when a run from this release should end soon: its repository drains, or another release is selected already."""
    release = package_dir.resolve().parent
    root = release.parent.parent
    if release.parent.name != "releases" or not (root / "current").exists():
        return False  # a checkout, not a managed release
    return (root / "current").resolve() != release or is_draining(root, repo_slug=repo_slug) is not None


def board_restart_target(root: Path | None, release: Path) -> Path | None:
    """Return the newly activated release directory when current moved away from a running board."""
    if root is None:
        return None
    try:
        selected = (root / "current").resolve()
    except OSError:
        return None
    return selected if selected != release.resolve() else None


def _activate(root: Path, version: str) -> None:
    release = root / "releases" / version
    if not release.is_dir():
        raise RuntimeError(f"staged release {version} is missing")
    link = root / f".current-{os.getpid()}"
    try:
        link.symlink_to(Path("releases") / version)
        os.replace(link, root / "current")
    finally:
        try:
            link.unlink()
        except FileNotFoundError:
            pass


CONTROL_MODULES = (
    "agent_mailbox.py", "agent_registry.py", "agent_scope.py", "agent_scope_exec.py",
    "controlled_agent.py", "agent_control_cli.py", "issue_branches.py",
)


def _validate_files(release: Path, expected: str) -> None:
    if _version(release) != expected:
        raise RuntimeError(f"installed version verification failed for {expected}")
    for source in release.rglob("*.py"):
        compile(source.read_bytes(), str(source), "exec")
    required = (release / "bin" / "pr-chain", release / "bin" / "pr-chain-loop",
                release / "bin" / "pr-chain-board", release / "chain" / "board" / "config.html",
                release / "chain" / "board_actions.py", release / "chain" / "board" / "cache.js",
                release / "chain" / "board" / "actions.js", release / "chain" / "board" / "runs.js",
                release / "chain" / "board" / "repo.js",
                release / "chain" / "doctor_report.py",
                *(release / "chain" / name for name in CONTROL_MODULES))
    missing = [str(p.relative_to(release)) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError("release is missing required entrypoints or board assets: " + ", ".join(missing))
    probe = subprocess.run([sys.executable, str(release / "pr_chain_kit" / "cli.py"), "path"], check=True,
                           timeout=10, capture_output=True, text=True)
    if Path(probe.stdout.strip()).resolve() != release.resolve():
        raise RuntimeError("installed pr-chain path validation returned the wrong release directory")


def _validate(root: Path, release: Path, expected: str) -> None:
    _validate_files(release, expected)
    if (root / "current").resolve() != release.resolve():
        raise RuntimeError("managed activation did not select the validated release")
    board_probe = """import importlib.machinery, importlib.util, sys, urllib.request
from http.server import ThreadingHTTPServer
import socketserver
from threading import Thread
sys.path.insert(0, sys.argv[1] + '/chain')
import os, pathlib, tempfile, tomllib
if not os.environ.get('PR_CHAIN_CONFIG'):
 # No configuration on this machine yet: check the release against a throwaway folder built from its own stock settings.
 import shared_config
 scratch = tempfile.TemporaryDirectory()
 stock = tomllib.loads(pathlib.Path(sys.argv[1], 'pr-chain.toml').read_text(encoding='utf-8'))
 os.environ['PR_CHAIN_CONFIG'] = str(shared_config.create_manifest(pathlib.Path(scratch.name, 'config'), pathlib.Path(sys.argv[1]), stock))
loader=importlib.machinery.SourceFileLoader('pr_chain_board_probe', sys.argv[1] + '/bin/pr-chain-board')
spec=importlib.util.spec_from_loader(loader.name, loader); board=importlib.util.module_from_spec(spec); loader.exec_module(board)
class ProbeServer(ThreadingHTTPServer):
 def server_bind(self):
  socketserver.TCPServer.server_bind(self)
  self.server_name, self.server_port = self.server_address
server=ProbeServer(('127.0.0.1', 0), board.H); Thread(target=server.serve_forever, daemon=True).start()
try:
 for route in ('/', '/config', '/wiki', '/spend', '/prs', '/issues'):
  with urllib.request.urlopen('http://127.0.0.1:%d%s' % (server.server_port, route), timeout=15) as response:
   assert response.status == 200 and response.headers.get_content_type() == 'text/html', route
 for route in ('/cache.js', '/actions.js', '/runs.js', '/repo.js'):
  with urllib.request.urlopen('http://127.0.0.1:%d%s' % (server.server_port, route), timeout=15) as response:
   assert response.status == 200 and response.headers.get_content_type() == 'text/javascript', route
finally: server.shutdown(); server.server_close()
"""
    live = default_config_path()  # the release must load the configuration this machine runs, when there is one
    probe_config = str(live) if live.suffix.lower() == ".json" and live.is_file() else ""
    probe = subprocess.run([sys.executable, "-B", "-c", board_probe, str(release)], timeout=60, check=False, capture_output=True,
                           text=True, env={**os.environ, "PR_CHAIN_CONFIG": probe_config, "PYTHONDONTWRITEBYTECODE": "1"})
    if probe.returncode:
        raise RuntimeError("release check failed: " + (probe.stderr.strip().splitlines() or ["no output"])[-1][:300])


def install(root: Path, source: Path, package_dir: Path) -> str:
    """Create an explicit managed install by copying this known kit; refuses existing roots."""
    root = root.expanduser().absolute()
    if root.is_symlink():
        raise RuntimeError(f"refusing symlinked installation root {root}")
    if root.exists():
        raise RuntimeError(f"refusing existing installation destination {root}")
    version = "v" + _version(package_dir)
    root.parent.mkdir(parents=True, exist_ok=True)
    stage_root = Path(tempfile.mkdtemp(prefix=f".{root.name}.install-", dir=root.parent))
    published = False
    (stage_root / "releases").mkdir()
    (stage_root / "bin").mkdir()
    (stage_root / "state").mkdir()
    stage = stage_root / "releases" / version
    stage.mkdir()
    try:
        # Copy only runtime source and data. Operator files remain outside the install root.
        for name in ("bin", "chain", "agent-kit", "examples", "starter-pack", "vendor", "pr-chain.toml", "SOFTWARE_DEVELOPMENT_LIFECYCLE.md"):
            item = source / name
            if item.exists():
                if item.is_symlink():
                    raise RuntimeError(f"refusing symlinked runtime source {item}")
                if item.is_dir() and any(Path(base, entry).is_symlink() for base, dirs, files in os.walk(item)
                                          for entry in dirs + files):
                    raise RuntimeError(f"refusing runtime source containing symlinks: {item}")
                shutil.copytree(item, stage / name, symlinks=False) if item.is_dir() else shutil.copy2(item, stage / name)
        defaults = Path("docs/specs/github-coordination/proposed")
        for section in ("approval", "github", "security", "workflow", "environments"):
            file = source / defaults / (section + ".json")
            if file.is_file():
                if not file.resolve().is_relative_to(source.resolve()) or file.is_symlink():
                    raise RuntimeError(f"refusing linked configuration template {file}")
                (stage / defaults).mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, stage / defaults / file.name)
        if package_dir.is_symlink() or any(Path(base, entry).is_symlink() for base, dirs, files in os.walk(package_dir)
                                           for entry in dirs + files):
            raise RuntimeError(f"refusing package source containing symlinks: {package_dir}")
        shutil.copytree(package_dir, stage / "pr_chain_kit", symlinks=False,
                        ignore=shutil.ignore_patterns("kit", "__pycache__", "*.pyc"))
        wrapper = stage_root / "bin" / "pr-chain"
        # Follow at most 40 symlink hops (the kernel's MAXSYMLINKS) so a link cycle fails instead of hanging.
        wrapper.write_text("#!/bin/sh\n"
                           "SELF=$0; case $SELF in /*|./*|../*) ;; *) SELF=./$SELF;; esac; N=0; "
                           "while [ -L \"$SELF\" ] && [ $N -lt 40 ]; do N=$((N+1)); L=$(readlink \"$SELF\"); "
                           "case $L in /*) SELF=$L;; *) SELF=$(dirname \"$SELF\")/$L;; esac; done\n"
                           "ROOT=$(CDPATH= cd \"$(dirname \"$SELF\")/..\" && pwd)\n"
                           "PR_CHAIN_MANAGED_PYTHONPATH=\"$ROOT/current\" exec \"${PYTHON:-python3}\" -B -c "
                           "'import os,runpy,sys; sys.path.insert(0, os.environ[\"PR_CHAIN_MANAGED_PYTHONPATH\"]); "
                           "runpy.run_module(\"pr_chain_kit.cli\", run_name=\"__main__\")' \"$@\"\n")
        wrapper.chmod(0o755)
        _validate_files(stage, version[1:])
        _activate(stage_root, version)
        _write_status(stage_root, {"installed_version": version, "available_version": version, "status": "installed", "checked_at": int(time.time()), "error": None})
        os.replace(stage_root, root)
        published = True
        final = root / "releases" / version
        _validate(root, final, version[1:])
        return version
    except BaseException:
        shutil.rmtree(stage_root, ignore_errors=True)
        # The root becomes visible only at the final directory rename, before the loopback probe.
        if published and root.exists() and not root.is_symlink():
            shutil.rmtree(root, ignore_errors=True)
        raise


def _stage_release(root: Path, tag: str, archive: bytes) -> Path:
    """Extract, validate, and place a release archive into <root>/releases/<tag> without moving current."""
    releases = root / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=releases))
    try:
        _extract(archive, stage)
        if _version(stage) != tag[1:]:
            raise RuntimeError(f"release tag {tag} does not match bundled version {_version(stage)}")
        _validate_files(stage, tag[1:])
        required = (stage / "bin" / "pr-chain", stage / "bin" / "pr-chain-loop",
                    stage / "bin" / "pr-chain-board", stage / "chain" / "board" / "config.html",
                    *(stage / "chain" / name for name in CONTROL_MODULES))
        if any(not p.is_file() for p in required):
            raise RuntimeError("release archive is missing required entrypoints or board assets")
        probe = subprocess.run([sys.executable, "-B", "-m", "pr_chain_kit.cli", "path"], check=True,
                               timeout=10, capture_output=True, text=True, cwd=stage,
                               env={**os.environ, "PYTHONPATH": str(stage), "PYTHONDONTWRITEBYTECODE": "1"})
        if Path(probe.stdout.strip()).resolve() != stage.resolve():
            raise RuntimeError("staged pr-chain path validation returned the wrong installation root")
        final = releases / tag
        if final.exists():
            _validate_files(final, tag[1:])
            shutil.rmtree(stage)
        else:
            os.replace(stage, final)
        return final
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _activate_and_validate(root: Path, tag: str, final: Path, status_record: dict) -> str:
    previous = (root / "current").resolve().name
    status_record["status"] = "activating"
    _write_status(root, status_record)
    _activate(root, tag)
    try:
        _validate(root, final, tag[1:])
    except Exception:
        _activate(root, previous)
        raise
    return previous


def check(
    root: Path,
    *,
    min_interval: int = 0,
    config_path: Path | None = None,
    activate: bool = False,
    allow_breaking: bool = False,
) -> dict:
    """Check GitHub releases, stage any newer release, evaluate migrations, and optionally activate non-breaking ones."""
    root = _managed_root(root)
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous_status = _read_json(_status_path(root)) or {}
        if min_interval and time.time() - int(previous_status.get("checked_at", 0) or 0) < min_interval:
            previous_status["installed_version"] = (root / "current").resolve().name
            previous_status["_throttled"] = True
            return previous_status
        installed = (root / "current").resolve().name
        status_rec: dict = {
            "installed_version": installed,
            "available_version": None,
            "staged_version": None,
            "status": "checking",
            "checked_at": int(time.time()),
            "error": None,
            "breaking": False,
            "summary": "",
            "notes": [],
            "migration": None,
        }
        try:
            tag, archive = latest_release()
            if not tag:
                status_rec["status"] = "no-release"
                _write_status(root, status_rec)
                return status_rec
            status_rec["available_version"] = tag
            available_tuple, installed_tuple = _tag_version(tag), _tag_version(installed)
            if tag == installed:
                status_rec["status"] = "current"
            elif installed_tuple is not None and available_tuple is not None and available_tuple < installed_tuple:
                status_rec["status"] = "newer-installed"
            else:
                final = _stage_release(root, tag, archive)
                status_rec["staged_version"] = tag
                plan = migrations.plan_migration(installed, tag, final, config_path)
                status_rec["breaking"] = bool(plan["breaking"])
                status_rec["summary"] = plan.get("summary") or ""
                status_rec["notes"] = list(plan.get("notes") or [])
                status_rec["migration"] = plan
                active_req = _read_json(_request_path(root))
                if active_req and active_req.get("state") == "draining" and active_req.get("target_version") == tag:
                    status_rec["status"] = "draining"
                elif plan["breaking"] and not allow_breaking:
                    status_rec["status"] = "needs-migration"
                elif not activate:
                    status_rec["status"] = "available"
                else:
                    _activate_and_validate(root, tag, final, status_rec)
                    status_rec["installed_version"] = tag
                    status_rec["breaking"] = False
                    status_rec["status"] = "updated"
        except (OSError, ValueError, TypeError, RuntimeError, LookupError, SyntaxError,
                subprocess.SubprocessError, tarfile.TarError, urllib.error.URLError) as exc:
            status_rec["status"] = "error"
            status_rec["error"] = str(exc)
        _write_status(root, status_rec)
        return status_rec


def update(
    root: Path,
    *,
    activate: bool = True,
    min_interval: int = 0,
    config_path: Path | None = None,
    allow_breaking: bool = False,
) -> dict:
    return check(
        root,
        min_interval=min_interval,
        config_path=config_path,
        activate=activate,
        allow_breaking=allow_breaking,
    )


def maybe_check(root: Path, *, interval: int = 6 * 60 * 60, config_path: Path | None = None) -> dict | None:
    """Shared throttled check-only pass that stages releases and evaluates migrations without activating."""
    result = check(root, min_interval=interval, config_path=config_path, activate=False)
    return None if result.pop("_throttled", False) else result


def maybe_update(root: Path, *, interval: int = 6 * 60 * 60, config_path: Path | None = None) -> dict | None:
    """Automatic loop check with a shared six-hour throttle across all loop processes."""
    result = update(root, min_interval=interval, config_path=config_path)
    return None if result.pop("_throttled", False) else result


def _prepare_upgrade_locked(root: Path, version: str | None) -> tuple[str, dict, str, Path]:
    installed = (root / "current").resolve().name
    cur_status = _read_json(_status_path(root)) or {"installed_version": installed}
    target = str(version or cur_status.get("staged_version") or cur_status.get("available_version") or "").strip()
    if not target or not _tag_version(target):
        raise ValueError("no staged release version is available to upgrade to")
    if target == installed:
        raise ValueError(f"{target} is already installed")
    releases_root = (root / "releases").resolve()
    final = (releases_root / target).resolve()
    if final.parent != releases_root or not final.is_dir():
        raise ValueError(f"release {target} is not staged; run a release check first")
    _validate_files(final, target[1:])
    existing = _read_json(_request_path(root))
    if existing and existing.get("state") == "activating":
        raise ValueError("an upgrade activation is already in progress")
    return installed, cur_status, target, final


def _commit_upgrade_request_locked(
    root: Path,
    installed: str,
    cur_status: dict,
    target: str,
    plan: dict,
    *,
    requested_by: str,
    config_migrated: bool,
    repo_slug: str | None,
) -> dict:
    existing = _read_json(_request_path(root))
    if existing and existing.get("state") == "draining":
        if existing.get("target_version") != target:
            raise ValueError(f"an upgrade drain to {existing.get('target_version')} is already in progress")
        return {
            **cur_status,
            "status": "draining",
            "upgrade_request": existing,
            "active_chains": total_active_chains(root, repo_slug=existing.get("repo_slug")),
        }
    req = {
        "target_version": target,
        "requested_at": int(time.time()),
        "requested_by": str(requested_by or "board"),
        "state": "draining",
        "config_migrated": bool(config_migrated),
        "error": None,
    }
    if repo_slug:
        req["repo_slug"] = repo_slug
    _write_json_atomic(_request_path(root), req)
    cur_status.update(
        installed_version=installed,
        available_version=target,
        staged_version=target,
        status="draining",
        breaking=False if config_migrated else bool(plan["breaking"]),
        migration=plan,
        error=None,
    )
    _write_status(root, cur_status)
    return {**cur_status, "upgrade_request": req, "active_chains": total_active_chains(root, repo_slug=repo_slug)}


def _config_repo_slug(config_path: Path | None) -> str | None:
    """Read the effective requesting repo from the environment or supported config formats."""
    override = os.environ.get("KIT_REPO")
    if override and override.strip():
        return override.strip()
    if config_path is None:
        return None
    path = Path(config_path).expanduser()
    try:
        if path.suffix.lower() == ".toml":
            settings = tomllib.loads(path.read_text(encoding="utf-8"))
        else:
            from .cli import shared_config_module

            sections, _, _, _ = shared_config_module().load_manifest(path)
            settings = sections.get("settings", {})
    except (OSError, ValueError, KeyError, TypeError):
        return None
    repo = settings.get("repo", {}) if isinstance(settings, dict) else {}
    slug = repo.get("slug") if isinstance(repo, dict) else None
    return slug.strip() if isinstance(slug, str) and slug.strip() else None


def _restore_file_atomic(path: Path, data: bytes | None, mode: int) -> None:
    if data is None:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(f"{path.name}.{os.getpid()}.rollback.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def request_upgrade(
    root: Path,
    version: str | None = None,
    *,
    requested_by: str = "board",
    config_path: Path | None = None,
    config_migrated: bool = False,
    repo_slug: str | None = None,
) -> dict:
    """Initiate a coordinated drain-and-upgrade for a staged release; refuses unmigrated breaking releases."""
    root = _managed_root(root)
    repo_slug = repo_slug or _config_repo_slug(config_path)
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        installed, cur_status, target, final = _prepare_upgrade_locked(root, version)
        plan = migrations.plan_migration(installed, target, final, config_path)
        if plan["breaking"] and not config_migrated:
            raise ValueError(f"release {target} contains breaking configuration changes and requires migration before upgrading")
        if config_path is not None:
            cfg_err = migrations.probe_config(final, config_path)
            if cfg_err:
                raise ValueError(f"configuration is not compatible with {target}: {cfg_err}")
        return _commit_upgrade_request_locked(
            root,
            installed,
            cur_status,
            target,
            plan,
            requested_by=requested_by,
            config_migrated=config_migrated,
            repo_slug=repo_slug,
        )


def migrate_and_request_upgrade(
    root: Path,
    version: str | None = None,
    *,
    config_path: Path,
    answers: dict | None = None,
    raw_toml: str | None = None,
    requested_by: str = "board-migration",
    repo_slug: str | None = None,
) -> dict:
    """Atomically validate upgrade preconditions, migrate pr-chain.toml, and queue the drain under update.lock."""
    root = _managed_root(root)
    repo_slug = repo_slug or _config_repo_slug(config_path)
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        installed, cur_status, target, final = _prepare_upgrade_locked(root, version)
        cfg = Path(config_path).expanduser()
        orig_bytes = cfg.read_bytes() if cfg.is_file() else None
        orig_mode = stat.S_IMODE(cfg.stat().st_mode) if cfg.is_file() else 0o600
        req_path = _request_path(root)
        prev_req_bytes = req_path.read_bytes() if req_path.is_file() else None
        prev_req_mode = stat.S_IMODE(req_path.stat().st_mode) if req_path.is_file() else 0o644
        applied = migrations.apply_migration(installed, target, final, cfg, answers or {}, raw_toml=raw_toml)
        try:
            cfg_err = migrations.probe_config(final, cfg)
            if cfg_err:
                raise ValueError(f"configuration is not compatible with {target}: {cfg_err}")
            plan = migrations.plan_migration(installed, target, final, cfg)
            result = _commit_upgrade_request_locked(
                root,
                installed,
                cur_status,
                target,
                plan,
                requested_by=requested_by,
                config_migrated=True,
                repo_slug=repo_slug,
            )
            return {**result, "backup": applied["backup"], "diff": applied["diff"]}
        except BaseException:
            try:
                _restore_file_atomic(cfg.resolve(), orig_bytes, orig_mode)
            finally:
                try:
                    _restore_file_atomic(req_path, prev_req_bytes, prev_req_mode)
                finally:
                    Path(applied["backup"]).unlink(missing_ok=True)
            raise


def cancel_upgrade(root: Path) -> dict:
    """Cancel a pending drain before activation begins."""
    root = _managed_root(root)
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        req = _read_json(_request_path(root))
        if not req or req.get("state") != "draining":
            raise ValueError("no draining upgrade is active to cancel")
        req["state"] = "cancelled"
        req["cancelled_at"] = int(time.time())
        _write_json_atomic(_request_path(root), req)
        cur_status = _read_json(_status_path(root)) or {}
        cur_status["installed_version"] = (root / "current").resolve().name
        cur_status["status"] = "needs-migration" if cur_status.get("breaking") else "available"
        cur_status["error"] = None
        _write_status(root, cur_status)
        return {**cur_status, "upgrade_request": req}


def complete_upgrade_if_drained(
    root: Path,
    *,
    config_path: Path | None = None,
    extra_active: int = 0,
    repo_slug: str | None = None,
) -> dict | None:
    """Activate a requested upgrade once the requesting repo's live loops have drained.

    One that a loop asked for by itself has no config change, so it waits for no job: each runs from its own release (#949).
    """
    root = _managed_root(root)
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        req = _read_json(_request_path(root))
        if not req or req.get("state") != "draining":
            return None
        requested_slug = req.get("repo_slug")
        if requested_slug and repo_slug and str(requested_slug).casefold() != repo_slug.casefold():
            return None
        drain_slug = requested_slug
        target = str(req.get("target_version") or "")
        installed = (root / "current").resolve().name
        if target == installed:
            req["state"] = "done"
            _write_json_atomic(_request_path(root), req)
            return {"state": "done", "installed_version": installed, "previous_version": installed}
        active = total_active_chains(root, repo_slug=drain_slug) + max(0, int(extra_active))
        if active > 0 and req.get("requested_by") != "auto":
            return {"state": "draining", "active_chains": active, "target_version": target}
        final = root / "releases" / target
        cur_status = _read_json(_status_path(root)) or {
            "installed_version": installed,
            "available_version": target,
            "staged_version": target,
            "checked_at": int(time.time()),
        }
        try:
            if not final.is_dir():
                raise RuntimeError(f"staged release {target} is missing")
            _validate_files(final, target[1:])
            if config_path is not None:
                cfg_err = migrations.probe_config(final, config_path)
                if cfg_err:
                    raise RuntimeError(f"configuration rejected by {target}: {cfg_err}")
            req["state"] = "activating"
            _write_json_atomic(_request_path(root), req)
            previous = _activate_and_validate(root, target, final, cur_status)
            req["state"] = "done"
            req["completed_at"] = int(time.time())
            req["error"] = None
            _write_json_atomic(_request_path(root), req)
            cur_status.update(
                installed_version=target,
                available_version=target,
                staged_version=target,
                status="updated",
                breaking=False,
                error=None,
            )
            _write_status(root, cur_status)
            return {"state": "done", "installed_version": target, "previous_version": previous}
        except (OSError, ValueError, TypeError, RuntimeError, LookupError, SyntaxError,
                subprocess.SubprocessError, tarfile.TarError, urllib.error.URLError) as exc:
            req["state"] = "failed"
            req["error"] = str(exc)
            _write_json_atomic(_request_path(root), req)
            cur_status.update(installed_version=(root / "current").resolve().name, status="error", error=str(exc))
            _write_status(root, cur_status)
            return {"state": "failed", "error": str(exc), "target_version": target}


def loop_restart_target(root: Path | None, release: Path) -> Path | None:
    """Select a newly activated release for a loop to adopt before starting more work."""
    if root is None:
        return None
    selected = (root / "current").resolve()
    return selected if selected != release.resolve() else None


def launch_if_current(
    root: Path,
    release: Path,
    launch,
    *,
    repo_slug: str | None = None,
    allow_during_drain: bool = False,
):
    """Serialize a loop's final release check and process launch with update activation."""
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        selected = (root / "current").resolve()
        req = _read_json(_request_path(root))
        draining = req and req.get("state") == "draining" and req.get("target_version") != selected.name
        requested_slug = req.get("repo_slug") if req else None
        if requested_slug and repo_slug and str(requested_slug).casefold() != repo_slug.casefold():
            draining = False
        if selected != release.resolve() or (draining and not allow_during_drain):
            return None
        return launch()


def status(root: Path, *, config_path: Path | None = None, auto_enabled: bool | None = None) -> dict:
    root = _managed_root(root)
    lock_path = root / "state" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(_status_path(root).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            data = {"available_version": None, "status": "unknown", "error": None}
        installed = (root / "current").resolve().name
        if data.get("status") == "activating":
            available = data.get("available_version")
            old = data.get("installed_version")
            if installed == available and _tag_version(installed):
                try:
                    _validate(root, root / "releases" / installed, installed[1:])
                    data.update(status="recovered", error=None)
                except Exception as exc:
                    if old and (root / "releases" / old).is_dir():
                        _activate(root, old)
                        installed = old
                    data.update(status="error", error=f"interrupted activation failed validation: {exc}")
            else:
                data.update(status="interrupted", error="activation did not switch versions; previous version remains selected")
            data["installed_version"] = installed
            _write_status(root, data)
        req = _read_json(_request_path(root))
        loops = active_loops(root)
        drain_slug = req.get("repo_slug") if req and req.get("state") == "draining" else None
        active_chains = sum(
            max(0, int(item.get("active_chains", 0)))
            for item in loops
            if drain_slug is None or str(item.get("slug", "")).casefold() == str(drain_slug).casefold()
        )
        if req and req.get("state") == "draining" and req.get("target_version") != installed:
            data["status"] = "draining"
        data["installed_version"] = installed
        data.setdefault("staged_version", None)
        data.setdefault("breaking", False)
        data.setdefault("summary", "")
        data.setdefault("notes", [])
        data.setdefault("migration", None)
        if config_path is not None and data.get("staged_version") and data["staged_version"] != installed:
            staged_dir = root / "releases" / str(data["staged_version"])
            if staged_dir.is_dir():
                plan = migrations.plan_migration(installed, str(data["staged_version"]), staged_dir, config_path)
                data["migration"] = plan
                data["breaking"] = bool(plan["breaking"])
                if not data.get("summary") and plan.get("summary"):
                    data["summary"] = plan["summary"]
                if not data.get("notes") and plan.get("notes"):
                    data["notes"] = plan["notes"]
        data["managed"] = True
        data["upgrade_request"] = req
        data["loops"] = loops
        data["active_chains"] = active_chains
        if auto_enabled is not None:
            data["auto_enabled"] = bool(auto_enabled)
        return data
