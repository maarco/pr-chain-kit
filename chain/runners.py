"""Opt-in stage runners for SSH hosts, local containers, and provider-backed disposable VMs.

Cloud SDKs live outside this module. A provider owns controller-side credentials and implements the small
CloudProvider contract below; stage environment values never include cloud credentials.
"""
from __future__ import annotations

import math
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from . import config
    from .container_egress import DockerEgressNetwork
else:
    import config
    from container_egress import DockerEgressNetwork


class RunnerLimitError(RuntimeError):
    """A configured host, instance, lifetime, or spend limit prevents a stage from starting."""


@dataclass(frozen=True)
class RunnerTemplate:
    """Shared image, size, tool, and network description for container and cloud runners."""

    image: str
    size: str = "default"
    tools: tuple[str, ...] = ()
    network: str = "default"


_BIND_OPTIONS = {"--bind", "--ro-bind", "--dev-bind", "--bind-try", "--ro-bind-try", "--dev-bind-try"}
_REMOTE_SYSTEM_BINDS = {Path("/"), Path("/dev"), Path("/proc"), Path("/sys")}


def _protects_workspace(command, workspace):
    """Whether a controller-side read-only bind protects the stage worktree."""
    workspace = Path(workspace).resolve()
    return any(
        command[index] in ("--ro-bind", "--ro-bind-try")
        and command[index + 1] == command[index + 2]
        and Path(command[index + 1]).is_absolute()
        and Path(command[index + 1]) != Path("/")
        and workspace.is_relative_to(Path(command[index + 1]).resolve())
        for index in range(len(command) - 2)
    )


def _readonly_root(command):
    return any(command[index:index + 3] == ["--ro-bind", "/", "/"]
               for index in range(len(command) - 2))


def _bind_writable_home(command, home):
    """Expose the runner's own writable home through a read-only bwrap root."""
    if not command or Path(command[0]).name != "bwrap" or not _readonly_root(command):
        return command
    if any(command[index:index + 3] == ["--bind", home, home]
           for index in range(len(command) - 2)):
        return command
    try:
        boundary = command.index("--")
    except ValueError:
        return command
    return [*command[:boundary], "--bind", home, home, *command[boundary:]]


def _translate_bwrap_binds(command, remote_workspace, protect_workspace, writable_paths=()):
    """Keep only binds that refer to the runner filesystem or its mapped worktree."""
    if not command or Path(command[0]).name != "bwrap":
        return command
    workspace = Path(remote_workspace)
    writable_paths = tuple(Path(path) for path in writable_paths)
    translated = []
    index = 0
    while index < len(command):
        if command[index] == "--":
            if protect_workspace:
                translated.extend(["--ro-bind", str(workspace), str(workspace)])
            translated.extend(command[index:])
            break
        if command[index] in _BIND_OPTIONS and index + 2 < len(command):
            source, target = Path(command[index + 1]), Path(command[index + 2])
            in_workspace = (source.is_absolute() and target.is_absolute()
                            and source.is_relative_to(workspace) and target.is_relative_to(workspace))
            in_writable = (source.is_absolute() and target.is_absolute() and source == target
                           and any(source.is_relative_to(path) for path in writable_paths))
            safe_system = source == target and source in _REMOTE_SYSTEM_BINDS
            if not in_workspace and not in_writable and not safe_system:
                index += 3
                continue
        translated.append(command[index])
        index += 1
    return translated


def stage_environment(env, *, strip_secrets=False):
    """Strip provider credentials before handing an agent environment to any remote machine."""
    blocked = ("AWS_", "AZURE_", "ARM_", "LINODE_", "LKE_", "CLOUD_")
    result = {key: value for key, value in env.items()
              if key not in {"PR_CHAIN_RUNNER_BRIEF", "PR_CHAIN_RUNNER_OUTPUT_DIR"}
              and not key.upper().startswith(blocked)
              and key.upper() not in {"DO_TOKEN", "DO_ACCESS_TOKEN", "DIGITALOCEAN_TOKEN", "DIGITALOCEAN_ACCESS_TOKEN",
                                     "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "GH_CONFIG_DIR",
                                     "TMPDIR", "TMP", "TEMP",
                                     "MISE_GLOBAL_CONFIG_FILE", "MISE_CONFIG_DIR", "MISE_DATA_DIR", "MISE_STATE_DIR",
                                     "MISE_CACHE_DIR"}}
    if strip_secrets:
        secret_suffixes = ("_TOKEN", "_KEY", "_SECRET", "_PASSWORD", "_PASS", "_CREDENTIAL")
        token_prefixes = ("ghp_", "github_pat_", "gho_", "ghs_", "ghu_")
        secret_names = {"TOKEN", "KEY", "SECRET", "PASSWORD", "PASS", "CREDENTIAL", "APIKEY", "ACCESSKEY",
                        "AUTH", "AUTHORIZATION", "GIT_ASKPASS", "SSH_AUTH_SOCK"}
        blocked_proxy = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
        result = {key: value for key, value in result.items()
                  if not key.upper().endswith(secret_suffixes)
                  and not str(value).startswith(token_prefixes)
                  and key.upper() not in secret_names
                  and key.upper() not in blocked_proxy}
    return result


class SSHTransport:
    """Copy a stage directory to an SSH host, run it there, then copy the full result back."""

    def run(self, host, command, workspace, env, timeout, stdout=None, stderr=None):
        workspace = Path(workspace).resolve()
        output_dir = Path(env["PR_CHAIN_RUNNER_OUTPUT_DIR"]).resolve() if env.get("PR_CHAIN_RUNNER_OUTPUT_DIR") else None
        local_brief = Path(env["PR_CHAIN_RUNNER_BRIEF"]).resolve() if env.get("PR_CHAIN_RUNNER_BRIEF") else None
        remote = f"/tmp/pr-chain-{uuid.uuid4().hex}"
        remote_output = remote + "/stage-output"
        brief_name = f".pr-chain-brief-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as temp_dir:
            archive = Path(temp_dir) / "workspace.tar.gz"
            try:
                with tarfile.open(archive, "w:gz") as bundle:
                    bundle.add(workspace, arcname="workspace")
                    if output_dir:
                        bundle.add(output_dir, arcname="stage-output",
                                   filter=lambda item: None if Path(item.name).name == "no-gh" else item)
                    if local_brief and not local_brief.is_relative_to(workspace):
                        brief_copy = Path(temp_dir) / brief_name
                        brief_copy.write_text(local_brief.read_text().replace(
                            str(output_dir), remote_output) if output_dir else local_brief.read_text())
                        bundle.add(brief_copy, arcname=f"workspace/{brief_name}")
                with open(archive, "rb") as bundle:
                    subprocess.run(["ssh", host,
                                    (f"mkdir -p {shlex.quote(remote)} {shlex.quote(remote + '/no-gh')} && "
                                     f"tar -xzf - -C {shlex.quote(remote)}")],
                                   stdin=bundle, check=True, timeout=timeout)
                remote_cwd = remote + "/workspace"
                remote_env = stage_environment(env)
                for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
                    remote_env.pop(key, None)  # use the remote account's own home and CLI setup
                if env.get("GH_CONFIG_DIR"):
                    remote_env["GH_CONFIG_DIR"] = remote + "/no-gh"
                # The legacy reviewer protects the worktree by binding a controller-side parent
                # read-only. Recreate that protection at the remote workspace before dropping it.
                protect_workspace = _protects_workspace(command, workspace)
                remote_command = [part.replace(str(workspace), remote_cwd) for part in command]
                if output_dir:
                    remote_command = [part.replace(str(output_dir), remote_output) for part in remote_command]
                if local_brief and not local_brief.is_relative_to(workspace):
                    remote_command = [part.replace(str(local_brief), remote_cwd + "/" + brief_name) for part in remote_command]
                remote_command = _translate_bwrap_binds(
                    remote_command, remote_cwd, protect_workspace,
                    writable_paths=(remote_output,) if output_dir else (),
                )
                if _readonly_root(remote_command):
                    home_result = subprocess.run(
                        ["ssh", host, 'printf %s "$HOME"'], capture_output=True, text=True,
                        check=True, timeout=timeout,
                    )
                    remote_home = (getattr(home_result, "stdout", "") or "").strip()
                    if not remote_home.startswith("/"):
                        remote_home = "/tmp/pr-chain-home"
                    remote_env["HOME"] = remote_home
                    remote_command = _bind_writable_home(remote_command, remote_home)
                assignments = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in remote_env.items())
                run = f"cd {shlex.quote(remote_cwd)} && env {assignments} {shlex.join(remote_command)}"
                result = subprocess.run(["ssh", host, run], timeout=timeout, check=False,
                                        stdout=stdout, stderr=stderr)
                result_archive = Path(temp_dir) / "result.tar.gz"
                with open(result_archive, "wb") as out:
                    subprocess.run(["ssh", host,
                                    f"tar -czf - -C {shlex.quote(remote + '/workspace')} ."],
                                   stdout=out, check=True, timeout=timeout)
                result_workspace = Path(temp_dir) / "result-workspace"
                result_workspace.mkdir()
                with tarfile.open(result_archive, "r:gz") as bundle:
                    bundle.extractall(result_workspace, filter="data")
                for path in workspace.iterdir():
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                for path in result_workspace.iterdir():
                    shutil.move(str(path), str(workspace / path.name))
                if output_dir:
                    output_archive = Path(temp_dir) / "stage-output.tar.gz"
                    with open(output_archive, "wb") as out:
                        subprocess.run(["ssh", host,
                                        f"tar -czf - -C {shlex.quote(remote_output)} ."],
                                       stdout=out, check=True, timeout=timeout)
                    output_result = Path(temp_dir) / "stage-output-result"
                    output_result.mkdir()
                    with tarfile.open(output_archive, "r:gz") as bundle:
                        bundle.extractall(output_result, filter="data")
                    returned_names = {path.name for path in output_result.iterdir()}
                    for path in output_dir.iterdir():
                        if path.name not in returned_names and path.name not in {"out.jsonl", "err.txt", "no-gh"}:
                            if path.is_dir() and not path.is_symlink():
                                shutil.rmtree(path)
                            else:
                                path.unlink()
                    for path in output_result.iterdir():
                        if path.name not in {"out.jsonl", "err.txt", "no-gh"}:
                            destination = output_dir / path.name
                            if destination.is_dir() and not destination.is_symlink():
                                shutil.rmtree(destination)
                            else:
                                destination.unlink(missing_ok=True)
                            shutil.move(str(path), str(destination))
                return result.returncode
            finally:
                subprocess.run(["ssh", host, f"rm -rf -- {shlex.quote(remote)}"], check=False, timeout=config.tune("remote_cleanup_timeout_seconds"),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if local_brief and not local_brief.is_relative_to(workspace):
                    (workspace / brief_name).unlink(missing_ok=True)


class SSHRunner:
    """Round-robin host pool with a hard in-flight cap per host."""

    def __init__(self, hosts, per_host_limit=1, transport=None):
        if not hosts or per_host_limit < 1:
            raise ValueError("SSH runner needs hosts and a positive per-host limit")
        self.hosts = tuple(hosts)
        self.per_host_limit = int(per_host_limit)
        self.transport = transport or SSHTransport()
        self.active_by_host = {host: 0 for host in self.hosts}
        self._lock = threading.Lock()
        self._next = 0

    def run(self, command, workspace, env, timeout, stdout=None, stderr=None):
        with self._lock:
            available = [self.hosts[(self._next + i) % len(self.hosts)] for i in range(len(self.hosts))
                         if self.active_by_host[self.hosts[(self._next + i) % len(self.hosts)]] < self.per_host_limit]
            if not available:
                raise RunnerLimitError("all SSH hosts reached their per-host stage limit")
            host = available[0]
            self._next = (self.hosts.index(host) + 1) % len(self.hosts)
            self.active_by_host[host] += 1
        try:
            return self.transport.run(host, command, workspace, env, timeout, stdout=stdout, stderr=stderr)
        finally:
            with self._lock:
                self.active_by_host[host] -= 1


class ContainerRunner:
    """Run a stage in a local Docker-compatible container using the shared runner template."""

    def __init__(self, template: RunnerTemplate, runtime="docker"):
        self.template = template
        self.runtime = runtime

    def run(self, command, workspace, env, timeout, stdout=None, stderr=None, *, egress_allowlist=None,
            workspace_read_only=False):
        workspace = Path(workspace).resolve()
        output_dir = Path(env["PR_CHAIN_RUNNER_OUTPUT_DIR"]).resolve() if env.get("PR_CHAIN_RUNNER_OUTPUT_DIR") else None
        local_brief = Path(env["PR_CHAIN_RUNNER_BRIEF"]).resolve() if env.get("PR_CHAIN_RUNNER_BRIEF") else None
        egress = (DockerEgressNetwork(self.runtime, self.template.image, self.template.network, egress_allowlist)
                  if egress_allowlist is not None else None)
        worker_name = "pr-chain-stage-" + uuid.uuid4().hex[:20] if egress else None
        try:
            network = egress.start() if egress else self.template.network
            with tempfile.TemporaryDirectory() as temp_dir:
                args = [self.runtime, "run", "--rm", "--network", network,
                        "--volume", f"{workspace}:/workspace{':ro' if workspace_read_only else ''}",
                        "--workdir", "/workspace"]
                if worker_name:
                    args.extend(("--name", worker_name))
                if egress:
                    args.extend(("--dns", "127.0.0.1"))
                if output_dir:
                    args.extend(["--volume", f"{output_dir}:/pr-chain-output"])
                args.extend(["--tmpfs", "/tmp/pr-chain-home"])
                brief_container_path = None
                if local_brief and not local_brief.is_relative_to(workspace):
                    brief_copy = Path(temp_dir) / "brief.md"
                    brief_copy.write_text(local_brief.read_text().replace(
                        str(output_dir), "/pr-chain-output") if output_dir else local_brief.read_text())
                    args.extend(["--volume", f"{brief_copy}:/pr-chain-brief:ro"])
                    brief_container_path = "/pr-chain-brief"
                if self.template.size != "default":
                    args.extend(["--cpus", self.template.size])
                remote_env = stage_environment(env, strip_secrets=egress is not None)
                if env.get("GH_CONFIG_DIR"):
                    remote_env["GH_CONFIG_DIR"] = "/tmp/pr-chain-no-gh"
                for key, value in remote_env.items():
                    args.extend(["--env", f"{key}={value}"])
                if egress:
                    egress.add_proxy_environment(args)
                args.extend(["--env", "HOME=/tmp/pr-chain-home", "--env", "XDG_CONFIG_HOME=/tmp/pr-chain-home/.config",
                             "--env", "XDG_DATA_HOME=/tmp/pr-chain-home/.local/share", "--env",
                             "XDG_CACHE_HOME=/tmp/pr-chain-home/.cache"])
                mapped = [part.replace(str(workspace), "/workspace") for part in command]
                if output_dir:
                    mapped = [part.replace(str(output_dir), "/pr-chain-output") for part in mapped]
                if local_brief and not local_brief.is_relative_to(workspace) and brief_container_path:
                    mapped = [part.replace(str(local_brief), brief_container_path) for part in mapped]
                protect_workspace = _protects_workspace(command, workspace)
                if mapped and Path(mapped[0]).name == "bwrap":
                    mapped = _translate_bwrap_binds(
                        mapped, "/workspace", protect_workspace,
                        writable_paths=("/pr-chain-output",) if output_dir else (),
                    )
                    mapped = _bind_writable_home(mapped, "/tmp/pr-chain-home")
                if self.template.tools:
                    checks = "; ".join(f"command -v {shlex.quote(tool)} >/dev/null || exit 127" for tool in self.template.tools)
                    mapped = ["sh", "-lc", f"{checks}; exec \"$@\"", "pr-chain-tools", *mapped]
                args.extend([self.template.image, *mapped])
                return subprocess.run(args, timeout=timeout, check=False, stdout=stdout, stderr=stderr).returncode
        finally:
            if egress:
                egress.stop_worker(worker_name)
                egress.close(stderr=stderr)


class CloudProvider:
    """Provider interface. Implementations keep credentials in the controller process."""

    def list_tagged(self, tags):
        raise NotImplementedError

    def create(self, template, tags):
        raise NotImplementedError

    def healthy(self, instance):
        raise NotImplementedError

    def run_stage(self, instance, command, workspace, env, timeout, *, stdout=None, stderr=None):
        raise NotImplementedError

    def delete(self, instance):
        """Permanently delete an instance; providers must not substitute a stop/power-off operation."""
        raise NotImplementedError


class ManagedCloudRunner:
    """On-demand, reusable VM manager with hard concurrency, lifetime, spend, and idle bounds."""

    def __init__(self, provider: CloudProvider, template: RunnerTemplate, *, max_instances, max_lifetime,
                 max_spend, hourly_rate, idle_timeout, tags):
        limits = (max_lifetime, max_spend, hourly_rate, idle_timeout)
        if type(max_instances) is not int or max_instances < 1:
            raise ValueError("cloud runner max_instances must be a positive integer")
        try:
            valid = all(type(value) in (int, float) and value >= 0 and math.isfinite(value) for value in limits)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("cloud runner limits must be finite nonnegative numbers")
        self.provider, self.template = provider, template
        self.max_instances, self.max_lifetime = int(max_instances), float(max_lifetime)
        self.max_spend, self.hourly_rate, self.idle_timeout = float(max_spend), float(hourly_rate), float(idle_timeout)
        self.tags = {**tags, "runner": "pr-chain"}
        self._instances = {}
        self._spent = 0.0
        self._lock = threading.RLock()
        self._timer = None
        self._timer_deadline = None

    def cleanup_leftovers(self):
        """Delete provider instances carrying this runner's tags, including remnants from a dead controller."""
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = self._timer_deadline = None
            owned = {**self.tags}
            for instance in self.provider.list_tagged(owned):
                self.provider.delete(instance)
            self._instances.clear()

    def _delete(self, instance_id, item):
        self.provider.delete(item["instance"])
        elapsed = max(0.0, time.monotonic() - item["started"])
        self._spent += elapsed * self.hourly_rate / 3600
        del self._instances[instance_id]

    def _acquire(self):
        now = time.monotonic()
        with self._lock:
            for instance_id, item in list(self._instances.items()):
                expired = now >= item["started"] + self.max_lifetime
                unhealthy = not self.provider.healthy(item["instance"])
                idle = not item["busy"] and now >= item["last_used"] + self.idle_timeout
                if expired or unhealthy or idle:
                    if item["busy"]:
                        continue
                    self._delete(instance_id, item)
            for instance_id, item in self._instances.items():
                if not item["busy"] and self.provider.healthy(item["instance"]):
                    item["busy"] = True
                    return instance_id, item
            if len(self._instances) >= self.max_instances:
                raise RunnerLimitError("cloud instance limit reached")
            reserve = self.hourly_rate * self.max_lifetime / 3600
            if self._spent + sum(i["reserved"] for i in self._instances.values()) + reserve > self.max_spend:
                raise RunnerLimitError("cloud spend limit reached")
            tags = {**self.tags, "created": str(int(now))}
            instance = self.provider.create(self.template, tags)
            instance_id = instance["id"]
            item = {"instance": instance, "started": now, "last_used": now, "busy": True, "reserved": reserve}
            self._instances[instance_id] = item
            return instance_id, item

    def run(self, command, workspace, env, timeout, stdout=None, stderr=None):
        _, item = self._acquire()
        try:
            remaining = max(0.0, self.max_lifetime - (time.monotonic() - item["started"]))
            timeout = remaining if timeout is None else min(timeout, remaining)
            return self.provider.run_stage(item["instance"], command, workspace, stage_environment(env), timeout,
                                           stdout=stdout, stderr=stderr)
        finally:
            with self._lock:
                item["last_used"], item["busy"] = time.monotonic(), False
                self._schedule_cleanup()

    def _schedule_cleanup(self):
        """Arm one controller-side timer for the next idle or lifetime deadline."""
        now = time.monotonic()
        deadlines = [min(item["started"] + self.max_lifetime, item["last_used"] + self.idle_timeout)
                     for item in self._instances.values() if not item["busy"]]
        if not deadlines:
            if self._timer:
                self._timer.cancel()
            self._timer = self._timer_deadline = None
            return
        deadline = min(deadlines)
        if self._timer and self._timer_deadline == deadline:
            return
        if self._timer:
            self._timer.cancel()
        self._timer_deadline = deadline
        self._timer = threading.Timer(max(0.0, deadline - now), self._scheduled_cleanup)
        self._timer.daemon = True
        self._timer.start()

    def _scheduled_cleanup(self):
        with self._lock:
            self._timer = self._timer_deadline = None
        self.cleanup_idle()

    def cleanup_idle(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            for instance_id, item in list(self._instances.items()):
                expired = now >= item["started"] + self.max_lifetime
                idle = not item["busy"] and now >= item["last_used"] + self.idle_timeout
                if not item["busy"] and (expired or idle):
                    self._delete(instance_id, item)
            self._schedule_cleanup()
