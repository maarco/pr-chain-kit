"""Opt-in Linux user-systemd containment for a single agent invocation.

This primitive does not grant board controls or release claims. A caller must keep
ownership of the instance for the entire run and handle unavailable user systemd
explicitly. A startup error does not prove the process has stopped: callers must
retain ownership until they independently verify cleanup.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

if __package__:
    from . import config
else:
    import config

def _environment_buffer(stdout):
    """Keep the filtered environment off argv and prefer memory over system temp."""
    if hasattr(os, "memfd_create"):
        try:
            return os.fdopen(os.memfd_create("pr-chain-agent-env"), "w+b")
        except OSError:
            pass
    name = getattr(stdout, "name", None)
    directory = str(Path(name).parent) if isinstance(name, str) else None
    return tempfile.TemporaryFile(mode="w+b", dir=directory)


class ScopeError(RuntimeError):
    """The scope could not be started or its termination could not be verified."""


class AgentScope:
    def __init__(self):
        if (sys.platform != "linux" or not shutil.which("systemd-run") or not shutil.which("systemctl")
                or not Path("/sys/fs/cgroup/cgroup.controllers").is_file()):
            raise ScopeError("user systemd scope containment requires Linux and cgroup v2")
        self.unit = f"pr-chain-agent-{uuid.uuid4().hex}.scope"
        self.process = None
        self.registered = False
        self.group_path = None

    def _state(self):
        try:
            result = subprocess.run(["systemctl", "--user", "show", self.unit, "--property=ActiveState", "--value"],
                                    capture_output=True, text=True, timeout=config.tune("service_query_timeout_seconds"), check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ScopeError(f"cannot inspect agent scope: {exc}") from exc
        if result.returncode != 0:
            raise ScopeError("cannot inspect agent scope: " + result.stderr.strip()[:200])
        return result.stdout.strip()

    def _group(self):
        try:
            result = subprocess.run(["systemctl", "--user", "show", self.unit, "--property=ControlGroup", "--value"],
                                    capture_output=True, text=True, timeout=config.tune("service_query_timeout_seconds"), check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ScopeError(f"cannot inspect agent cgroup: {exc}") from exc
        group_path = result.stdout.strip()
        if (result.returncode or not group_path.startswith("/") or ".." in Path(group_path).parts
                or Path(group_path).name != self.unit):
            raise ScopeError("agent cgroup could not be identified")
        return group_path

    def start(self, command, *, cwd, env, stdout, stderr, startup_timeout=None):
        if self.process is not None:
            raise ScopeError("agent scope has already been started")
        # The scope launcher needs the user's bus even when the agent allowlist omits it.
        # Pass the filtered environment through an anonymous file descriptor and restore it
        # immediately before exec, so bus variables and secrets do not enter argv or leak
        # into the agent environment.
        launch_env = dict(env)
        for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if key in os.environ:
                launch_env[key] = os.environ[key]
        try:
            with _environment_buffer(stdout) as environment:
                environment.write(json.dumps(env).encode("utf-8"))
                environment.flush()
                environment.seek(0)
                argv = [shutil.which("systemd-run"), "--user", "--scope", "--quiet", "--unit", self.unit,
                        "--property=TimeoutStopSec=2s", sys.executable, str(Path(__file__).with_name("agent_scope_exec.py")),
                        str(environment.fileno()), *command]
                self.process = subprocess.Popen(argv, cwd=os.fspath(cwd), env=launch_env, stdin=subprocess.DEVNULL,
                                                stdout=stdout, stderr=stderr, start_new_session=True,
                                                pass_fds=(environment.fileno(),))
        except (OSError, TypeError, ValueError) as exc:
            raise ScopeError(f"cannot start agent scope: {exc}") from exc
        if startup_timeout is None:
            startup_timeout = config.tune("agent_start_timeout_seconds")
        deadline = time.monotonic() + startup_timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise ScopeError("agent exited before its scope was registered")
            if self._state() == "active":
                self.group_path = self._group()
                self.registered = True
                return self.process
            time.sleep(.05)
        raise ScopeError("agent scope did not become active before startup timed out")

    def stop(self):
        """Stop this unique scope, including after an uncertain startup, and verify termination."""
        if self.process is None:
            raise ScopeError("agent scope was not started")
        group_path = self.group_path or self._group()
        events = Path("/sys/fs/cgroup") / group_path.lstrip("/") / "cgroup.events"
        try:
            result = subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True, text=True,
                                    timeout=config.tune("agent_start_timeout_seconds"), check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ScopeError(f"cannot stop agent scope: {exc}") from exc
        if result.returncode and (self.process.poll() is None or self._state() not in ("inactive", "failed")):
            raise ScopeError("cannot stop agent scope: " + result.stderr.strip()[:200])
        try:
            self.process.wait(timeout=config.tune("service_query_timeout_seconds"))
        except subprocess.TimeoutExpired as exc:
            raise ScopeError("agent scope stopped but its launcher is still running") from exc
        if self._state() not in ("inactive", "failed"):
            raise ScopeError("agent scope termination could not be verified")
        try:
            populated = dict(line.split() for line in events.read_text().splitlines()).get("populated")
        except FileNotFoundError as exc:
            try:
                events.parent.stat()
            except FileNotFoundError:
                populated = "0"  # systemd removed the empty cgroup
            except OSError as stat_error:
                raise ScopeError(f"cannot verify agent cgroup: {stat_error}") from stat_error
            else:
                raise ScopeError("agent cgroup does not expose population state") from exc
        except (OSError, ValueError) as exc:
            raise ScopeError(f"cannot verify agent cgroup: {exc}") from exc
        if populated != "0":
            raise ScopeError("agent cgroup is still populated or cannot be verified")
