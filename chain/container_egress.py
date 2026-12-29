"""Docker network and proxy lifecycle for a container egress profile."""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import TextIO

if __package__:
    from . import config
else:
    import config


class DockerEgressNetwork:
    """Put the worker on an internal network and expose only the checked HTTPS proxy."""

    def __init__(self, runtime: str, image: str, external_network: str, allowlist, *, env=None):
        self.runtime = runtime
        self.image = image
        self.external_network = "bridge" if external_network == "default" else external_network
        self.allowlist = tuple(allowlist)
        self.env = dict(env) if env is not None else None
        suffix = uuid.uuid4().hex[:20]
        self.network = f"pr-chain-egress-{suffix}"
        self.proxy = f"pr-chain-egress-proxy-{suffix}"
        self.started = False
        self.network_created = False
        self.proxy_created = False

    @property
    def proxy_url(self):
        return "http://pr-chain-egress-proxy:3128"

    def _run(self, args, *, timeout=None):
        if timeout is None:
            timeout = config.tune("container_command_timeout_seconds")
        result = subprocess.run(
            list(map(str, args)), env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout, check=False,
        )
        if result.returncode:
            detail = (result.stderr or result.stdout or "container runtime command failed").strip()[-300:]
            raise RuntimeError(f"container egress setup failed: {detail}")
        return result

    def start(self):
        if self.allowlist and self.external_network == "none":
            raise ValueError("container egress allowlist requires an outbound Docker network for its proxy")
        try:
            self._run([self.runtime, "network", "create", "--internal",
                       "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                       "--opt", "com.docker.network.bridge.gateway_mode_ipv6=isolated", self.network])
            self.network_created = True
            proxy_network = self.external_network if self.allowlist else self.network
            args = [
                self.runtime, "run", "--rm", "--detach", "--pull=never", "--name", self.proxy,
                "--label", "pr-chain.egress-proxy=true", "--read-only", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--pids-limit=64", "--memory=128m",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "--network", proxy_network,
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=1m",
                "--mount", f"type=bind,src={Path(__file__).with_name('egress_proxy.py')},dst=/pr-chain-egress-proxy.py,readonly",
                "--env", "HOME=/tmp", "--env", "HTTP_PROXY=", "--env", "HTTPS_PROXY=", "--env", "ALL_PROXY=",
                "--env", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python3",
                self.image, "/pr-chain-egress-proxy.py",
            ]
            if not self.allowlist:
                args[args.index("--tmpfs"):args.index("--tmpfs")] = ["--network-alias", "pr-chain-egress-proxy"]
            for host in self.allowlist:
                args.extend(("--allow-host", host))
            self._run(args)
            self.proxy_created = True
            if self.allowlist:
                self._run([self.runtime, "network", "connect", "--alias", "pr-chain-egress-proxy",
                           self.network, self.proxy])
            self._wait_ready()
            self.started = True
            return self.network
        except BaseException:
            self.close()
            raise

    def _wait_ready(self):
        probe = [self.runtime, "exec", self.proxy, "python3", "-c",
                 f"import socket; s=socket.create_connection(('127.0.0.1', 3128), timeout={config.tune('container_probe_timeout_seconds')}); s.close()"]
        deadline = time.monotonic() + config.tune("container_start_wait_seconds")
        while time.monotonic() < deadline:
            try:
                self._run(probe, timeout=2)
                return
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                time.sleep(0.1)
        raise RuntimeError("container egress proxy did not become ready")

    def add_proxy_environment(self, args):
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            args.extend(("--env", f"{name}={self.proxy_url}"))
        for name in ("NO_PROXY", "no_proxy"):
            args.extend(("--env", f"{name}="))

    def stop_worker(self, name):
        for command in ([self.runtime, "stop", "--time", "1", name],
                        [self.runtime, "rm", "-f", name]):
            try:
                subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=config.tune("container_cleanup_timeout_seconds"), check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def close(self, *, stderr: TextIO | None = None, read_logs=True):
        if self.proxy_created:
            if read_logs:
                try:
                    logs = self._run([self.runtime, "logs", self.proxy], timeout=config.tune("container_logs_timeout_seconds")).stdout
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    logs = ""
                if logs and stderr is not None:
                    stderr.write(logs)
                    if not logs.endswith("\n"):
                        stderr.write("\n")
                    stderr.flush()
            for command in ([self.runtime, "stop", "--time", "1", self.proxy],
                            [self.runtime, "rm", "-f", self.proxy]):
                try:
                    subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=config.tune("container_cleanup_timeout_seconds"), check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self.proxy_created = False
        if self.network_created:
            try:
                subprocess.run([self.runtime, "network", "rm", self.network], env=self.env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=config.tune("container_cleanup_timeout_seconds"), check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self.network_created = False
        self.started = False
