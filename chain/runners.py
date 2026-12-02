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


class RunnerLimitError(RuntimeError):
    """A configured host, instance, lifetime, or spend limit prevents a stage from starting."""


@dataclass(frozen=True)
class RunnerTemplate:
    """Shared image, size, tool, and network description for container and cloud runners."""

    image: str
    size: str = "default"
    tools: tuple[str, ...] = ()
    network: str = "default"


def stage_environment(env):
    """Strip provider credentials before handing an agent environment to any remote machine."""
    blocked = ("AWS_", "AZURE_", "ARM_", "LINODE_", "LKE_", "CLOUD_")
    return {key: value for key, value in env.items()
            if key != "PR_CHAIN_RUNNER_BRIEF" and not key.upper().startswith(blocked)
            and key.upper() not in {"DO_TOKEN", "DO_ACCESS_TOKEN", "DIGITALOCEAN_TOKEN", "DIGITALOCEAN_ACCESS_TOKEN",
                                    "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "GH_CONFIG_DIR",
                                    "TMPDIR", "TMP", "TEMP"}}


class SSHTransport:
    """Copy a stage directory to an SSH host, run it there, then copy the full result back."""

    def run(self, host, command, workspace, env, timeout, stdout=None, stderr=None):
        workspace = Path(workspace).resolve()
        local_brief = Path(env["PR_CHAIN_RUNNER_BRIEF"]).resolve() if env.get("PR_CHAIN_RUNNER_BRIEF") else None
        remote = f"/tmp/pr-chain-{uuid.uuid4().hex}"
        brief_name = f".pr-chain-brief-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as temp_dir:
            archive = Path(temp_dir) / "workspace.tar.gz"
            try:
                with tarfile.open(archive, "w:gz") as bundle:
                    bundle.add(workspace, arcname="workspace")
                    if local_brief and not local_brief.is_relative_to(workspace):
                        bundle.add(local_brief, arcname=f"workspace/{brief_name}")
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
                assignments = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in remote_env.items())
                # The legacy reviewer protects the worktree by binding a controller-side parent
                # read-only. Recreate that protection at the remote workspace before dropping it.
                protect_workspace = any(
                    command[i] == "--ro-bind" and command[i + 1] == command[i + 2]
                    and Path(command[i + 1]).is_absolute() and command[i + 1] != "/"
                    and workspace.is_relative_to(Path(command[i + 1]).resolve())
                    for i in range(len(command) - 2)
                )
                remote_command = [part.replace(str(workspace), remote_cwd) for part in command]
                if local_brief and not local_brief.is_relative_to(workspace):
                    remote_command = [part.replace(str(local_brief), remote_cwd + "/" + brief_name) for part in remote_command]
                if remote_command and Path(remote_command[0]).name == "bwrap":
                    remote_workspace = Path(remote_cwd)
                    isolated = []
                    index = 0
                    while index < len(remote_command):
                        if remote_command[index] == "--":
                            if protect_workspace:
                                isolated.extend(["--ro-bind", remote_cwd, remote_cwd])
                            isolated.extend(remote_command[index:])
                            break
                        if remote_command[index] == "--ro-bind" and index + 2 < len(remote_command):
                            paths = (Path(remote_command[index + 1]), Path(remote_command[index + 2]))
                            if any(path.is_absolute() and path != Path("/")
                                   and not path.is_relative_to(remote_workspace) for path in paths):
                                index += 3
                                continue
                        isolated.append(remote_command[index])
                        index += 1
                    remote_command = isolated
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
                return result.returncode
            finally:
                subprocess.run(["ssh", host, f"rm -rf -- {shlex.quote(remote)}"], check=False, timeout=30,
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

    def run(self, command, workspace, env, timeout, stdout=None, stderr=None):
        workspace = Path(workspace).resolve()
        local_brief = Path(env["PR_CHAIN_RUNNER_BRIEF"]).resolve() if env.get("PR_CHAIN_RUNNER_BRIEF") else None
        args = [self.runtime, "run", "--rm", "--network", self.template.network,
                "--volume", f"{workspace}:/workspace", "--workdir", "/workspace"]
        if local_brief and not local_brief.is_relative_to(workspace):
            args.extend(["--volume", f"{local_brief}:/pr-chain-brief:ro"])
        if self.template.size != "default":
            args.extend(["--cpus", self.template.size])
        remote_env = stage_environment(env)
        if env.get("GH_CONFIG_DIR"):
            remote_env["GH_CONFIG_DIR"] = "/tmp/pr-chain-no-gh"
        for key, value in remote_env.items():
            args.extend(["--env", f"{key}={value}"])
        args.extend(["--env", "HOME=/tmp/pr-chain-home", "--env", "XDG_CONFIG_HOME=/tmp/pr-chain-home/.config",
                     "--env", "XDG_DATA_HOME=/tmp/pr-chain-home/.local/share", "--env",
                     "XDG_CACHE_HOME=/tmp/pr-chain-home/.cache"])
        mapped = [part.replace(str(workspace), "/workspace") for part in command]
        if local_brief and not local_brief.is_relative_to(workspace):
            mapped = [part.replace(str(local_brief), "/pr-chain-brief") for part in mapped]
        protect_workspace = any(
            command[i] == "--ro-bind" and command[i + 1] == command[i + 2]
            and Path(command[i + 1]).is_absolute() and command[i + 1] != "/"
            and workspace.is_relative_to(Path(command[i + 1]).resolve())
            for i in range(len(command) - 2)
        )
        if mapped and Path(mapped[0]).name == "bwrap":
            isolated = []
            index = 0
            while index < len(mapped):
                if mapped[index] == "--":
                    if protect_workspace:
                        isolated.extend(["--ro-bind", "/workspace", "/workspace"])
                    isolated.extend(mapped[index:])
                    break
                if mapped[index] == "--ro-bind" and index + 2 < len(mapped):
                    source = Path(mapped[index + 1])
                    target = Path(mapped[index + 2])
                    root_bind = source == Path("/") and target == Path("/")
                    if source.is_absolute() and str(source) != "/workspace" and not root_bind:
                        index += 3
                        continue
                isolated.append(mapped[index])
                index += 1
            mapped = isolated
        if self.template.tools:
            checks = "; ".join(f"command -v {shlex.quote(tool)} >/dev/null || exit 127" for tool in self.template.tools)
            mapped = ["sh", "-lc", f"{checks}; exec \"$@\"", "pr-chain-tools", *mapped]
        args.extend([self.template.image, *mapped])
        return subprocess.run(args, timeout=timeout, check=False, stdout=stdout, stderr=stderr).returncode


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
