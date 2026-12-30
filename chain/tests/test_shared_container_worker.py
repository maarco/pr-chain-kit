"""Offline smoke and cleanup tests for shared workers on the local Docker runner."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain.shared_authority import ResourceIdentity, ResourceKind, _kill_and_reap  # noqa: E402
from chain.shared_checkpoint import capture_checkpoint
from chain.shared_worker import (
    WorkerIsolationError,
    _container_supervisor,
    _stop_container_child,
    current_runner_supported,
    isolated_command,
    start_container_worker,
)

IMAGE = os.environ.get("PR_CHAIN_TEST_CONTAINER_IMAGE", "python:3.14-slim")
if not IMAGE or IMAGE.startswith("-") or any(char.isspace() for char in IMAGE) or "\0" in IMAGE:
    raise ValueError("PR_CHAIN_TEST_CONTAINER_IMAGE must be one Docker image reference")


def run(*args: str | Path, cwd: Path | None = None, check: bool = False, **kwargs):
    return subprocess.run(list(map(str, args)), check=check, cwd=cwd, text=True, capture_output=True, **kwargs)


def git(path: Path, *args: str) -> str:
    return run("git", "-C", path, *args, check=True).stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", "-b", "main", str(path)], check=True)
    git(path, "config", "user.name", "container worker test")
    git(path, "config", "user.email", "container-worker-test@example.invalid")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(path, "add", "tracked.txt")
    git(path, "commit", "--quiet", "-m", "base")
    # This is only a fixture string. The container must receive a new Git repo
    # with no host origin or source .git directory.
    git(path, "remote", "add", "origin", "https://fixture:fixture-publisher-secret@example.invalid/repo.git")
    return path


class ContainerRunnerPreflightTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="docker-preflight-test-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.socket_path = Path(self.temp.name) / "docker.sock"
        self.assertLessEqual(
            len(os.fsencode(self.socket_path)),
            100,
            "the Docker test socket must fit macOS sockaddr_un.sun_path",
        )
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(str(self.socket_path))

    def _preflight(self, *, platform="darwin", runtime_env=None, context_host=None, server_os="linux"):
        runtime_env = runtime_env or {"PATH": "/usr/bin", "HOME": self.temp.name}
        runtime = "/fixture/docker"

        def run(args, **_kwargs):
            if args[1:3] == ["context", "inspect"]:
                return subprocess.CompletedProcess(args, 0, context_host or f"unix://{self.socket_path}", "")
            if args[1:3] == ["info", "--format"]:
                return subprocess.CompletedProcess(args, 0, server_os, "")
            if args[1:3] == ["image", "inspect"]:
                return subprocess.CompletedProcess(args, 0, "sha256:fixture", "")
            self.fail(f"unexpected Docker command: {args}")

        with patch("chain.shared_worker.sys.platform", platform), \
             patch("chain.shared_worker._container_runtime", return_value=runtime), \
             patch("chain.shared_worker._docker_runtime_environment", return_value=runtime_env), \
             patch("chain.shared_worker.subprocess.run", side_effect=run) as docker_run:
            current_runner_supported("container", runtime="docker", image=IMAGE)
        return docker_run

    def test_container_worker_uses_shared_temp_root_on_macos(self) -> None:
        workspace = make_repo(Path(self.temp.name) / "macos-worktree")
        private_temp = Path(self.temp.name) / "macos-private-temp"
        private_temp.mkdir()
        with patch("chain.shared_worker.sys.platform", "darwin"), \
             patch("chain.shared_worker.tempfile.gettempdir", return_value=str(private_temp)), \
             patch("chain.shared_worker._sweep_dead_workers") as sweep:
            sandbox = isolated_command(["true"], workspace, {}, cwd=workspace, backend="container")
        self.addCleanup(sandbox.close)

        self.assertEqual(sandbox.root.parent, Path("/tmp"))
        sweep.assert_called_once_with(Path("/tmp"))

    def test_accepts_local_linux_docker_server_on_macos_and_linux(self) -> None:
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform):
                calls = self._preflight(platform=platform)
                self.assertEqual([call.args[0][1] for call in calls.call_args_list],
                                 ["context", "info", "image"])

    def test_rejects_nonlocal_docker_host_before_any_docker_call(self) -> None:
        runtime_env = {"PATH": "/usr/bin", "DOCKER_HOST": "tcp://docker.example.invalid:2376"}
        with (
            patch("chain.shared_worker.sys.platform", "darwin"),
            patch("chain.shared_worker._container_runtime", return_value="/fixture/docker"),
            patch("chain.shared_worker._docker_runtime_environment", return_value=runtime_env),
            patch("chain.shared_worker.subprocess.run") as docker_run,
            self.assertRaisesRegex(WorkerIsolationError, "local unix-socket"),
        ):
            current_runner_supported("container", runtime="docker", image=IMAGE)
        docker_run.assert_not_called()

    def test_rejects_remote_context_and_non_linux_server(self) -> None:
        with self.assertRaisesRegex(WorkerIsolationError, "local unix-socket"):
            self._preflight(context_host="ssh://docker.example.invalid")
        with self.assertRaisesRegex(WorkerIsolationError, "Linux Docker server"):
            self._preflight(server_os="windows")

    def test_cleanup_retries_when_daemon_finishes_create_after_cli_exits(self) -> None:
        env = {"DOCKER_HOST": f"unix://{self.socket_path}"}
        child = SimpleNamespace(poll=lambda: 1)
        with patch("chain.shared_worker._docker_stop"), \
             patch("chain.shared_worker.time.sleep") as sleep, \
             patch("chain.shared_worker.subprocess.run", side_effect=[
                 SimpleNamespace(returncode=1, stdout=""),
                 SimpleNamespace(returncode=0, stdout=""),
                 SimpleNamespace(returncode=0, stdout="fixture\n"),
             ]) as remove:
            _stop_container_child(child, "docker", "fixture", env)
        self.assertEqual(remove.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        for call in remove.call_args_list:
            self.assertEqual(call.args[0], ["docker", "rm", "-f", "fixture"])
            self.assertEqual(call.kwargs["env"], env)

    def test_a_client_that_just_exited_is_not_a_stop_error_on_macos(self) -> None:
        """macOS answers PermissionError when a group holds only an exited, unreaped process."""
        child = SimpleNamespace(pid=4242, poll=lambda: None, wait=lambda timeout=None: 0,
                                stdin=None, stdout=None, stderr=None)
        with patch("chain.shared_worker._docker_stop"), \
             patch("chain.shared_worker._docker_remove", return_value=True), \
             patch("sys.platform", "darwin"), \
             patch("os.killpg", side_effect=PermissionError) as killpg:
            _stop_container_child(child, "docker", "fixture", {})
            _kill_and_reap(child)
        self.assertEqual(killpg.call_count, 2)

    def test_timeout_keeps_its_exit_code_and_cleanup_when_a_docker_call_hangs(self) -> None:
        """A Docker command that outlives its own limit during cleanup must not turn a timed-out worker (124) into a
        runtime failure (125), and must not skip the cleanup steps after it."""
        spec_path = Path(self.temp.name) / "spec.json"
        spec = {"runtime": "docker", "runtime_env": {}, "container_name": "fixture", "parent_pid": os.getpid(),
                "timeout": 0.1, "argv": ["docker", "run"], "sandbox_root": self.temp.name}

        def hang(args=("docker", "run"), **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs.get("timeout"))

        for hung in ("stop", "rm"):
            with self.subTest(hung=hung):
                spec_path.write_text(json.dumps(spec), encoding="utf-8")
                child = SimpleNamespace(pid=4321, returncode=None, poll=lambda: None, wait=hang)
                calls = []

                def docker(args, hung=hung, calls=calls, **kwargs):
                    calls.append(args[1])
                    if args[1] == hung:
                        hang(args, **kwargs)
                    return SimpleNamespace(returncode=0, stdout="fixture\n")

                with patch("chain.shared_worker.os.getppid", return_value=os.getpid()), \
                     patch("chain.shared_worker.signal.signal"), \
                     patch("chain.shared_worker.sys.platform", "darwin"), \
                     patch("chain.shared_worker.os.killpg") as killpg, \
                     patch("chain.shared_worker.time.sleep"), \
                     patch("chain.shared_worker.subprocess.Popen", return_value=child), \
                     patch("chain.shared_worker.subprocess.run", side_effect=docker):
                    self.assertEqual(_container_supervisor(spec_path), 124)
                self.assertEqual(killpg.call_count, 2)  # SIGTERM then SIGKILL still reach the Docker client
                self.assertIn("stop", calls)
                self.assertGreaterEqual(calls.count("rm"), 2)  # the retry sweep and the final sweep both run

    def test_supervisor_catchall_reports_exception_type_once(self) -> None:
        spec_path = Path(self.temp.name) / "spec.json"
        spec = {"runtime": "docker", "runtime_env": {}, "container_name": "fixture", "parent_pid": os.getpid(),
                "timeout": 1, "argv": ["docker", "run"], "sandbox_root": self.temp.name}
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        stderr = io.StringIO()

        with patch("chain.shared_worker.os.getppid", return_value=os.getpid()), \
             patch("chain.shared_worker.signal.signal"), \
             patch("chain.shared_worker.sys.platform", "darwin"), \
             patch("chain.shared_worker.sys.stderr", stderr), \
             patch("chain.shared_worker.subprocess.Popen", side_effect=RuntimeError("private details")), \
             patch("chain.shared_worker.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="fixture\n")):
            self.assertEqual(_container_supervisor(spec_path), 125)

        self.assertEqual(stderr.getvalue().splitlines(), ["container supervisor stopped on RuntimeError; exit 125"])

    def test_supervisor_catchall_cleans_up_when_stderr_is_closed(self) -> None:
        class ClosedStderr:
            def write(self, _value: str) -> None:
                raise BrokenPipeError("closed")

        spec_path = Path(self.temp.name) / "spec.json"
        spec = {"runtime": "docker", "runtime_env": {}, "container_name": "fixture", "parent_pid": os.getpid(),
                "timeout": 1, "argv": ["docker", "run"], "sandbox_root": self.temp.name}
        spec_path.write_text(json.dumps(spec), encoding="utf-8")

        with patch("chain.shared_worker.os.getppid", return_value=os.getpid()), \
             patch("chain.shared_worker.signal.signal"), \
             patch("chain.shared_worker.sys.platform", "darwin"), \
             patch("chain.shared_worker.sys.stderr", ClosedStderr()), \
             patch("chain.shared_worker.subprocess.Popen", side_effect=RuntimeError("private")), \
             patch("chain.shared_worker.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="fixture\n")) as docker:
            self.assertEqual(_container_supervisor(spec_path), 125)

        docker.assert_called_once()
        self.assertEqual(docker.call_args.args[0], ["docker", "rm", "-f", "fixture"])

    def test_container_launch_and_cleanup_stay_on_resolved_socket(self) -> None:
        other_socket = Path(self.temp.name) / "other.sock"
        other_listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(other_listener.close)
        other_listener.bind(str(other_socket))
        runtime_env = {
            "PATH": "/usr/bin", "HOME": self.temp.name,
            "DOCKER_CONTEXT": "desktop-fixture",
            "DOCKER_HOST": f"unix://{other_socket}",
            "DOCKER_CONFIG": str(Path(self.temp.name) / "docker-config"),
        }
        runtime = "/fixture/docker"
        sandbox = SimpleNamespace(
            backend="container", root=Path(self.temp.name), env={},
            _inside_cwd="/workspace", command=["python3"], mounts=[],
        )

        def verify(args, **_kwargs):
            if args[1:3] == ["context", "inspect"]:
                self.assertEqual(args[-1], "desktop-fixture")
                return subprocess.CompletedProcess(args, 0, f"unix://{self.socket_path}", "")
            if args[1:3] == ["info", "--format"]:
                return subprocess.CompletedProcess(args, 0, "linux", "")
            if args[1:3] == ["image", "inspect"]:
                return subprocess.CompletedProcess(args, 0, "sha256:fixture", "")
            self.fail(f"unexpected Docker verification command: {args}")

        supervisor_process = SimpleNamespace(pid=4321, poll=lambda: None)
        with patch("chain.shared_worker._container_runtime", return_value=runtime), \
             patch("chain.shared_worker._docker_runtime_environment", return_value=runtime_env), \
             patch("chain.shared_worker.subprocess.run", side_effect=verify), \
             patch("chain.shared_worker._container_run_args", return_value=[runtime, "run"]), \
             patch("chain.shared_worker.subprocess.Popen", return_value=supervisor_process):
            worker = start_container_worker(sandbox, runtime="docker", image=IMAGE)

        spec = json.loads(worker.spec_path.read_text(encoding="utf-8"))
        pinned_env = spec["runtime_env"]
        expected_host = f"unix://{self.socket_path}"
        self.assertEqual(pinned_env["DOCKER_HOST"], expected_host)
        self.assertNotIn("DOCKER_CONTEXT", pinned_env)
        self.assertEqual(pinned_env["DOCKER_CONFIG"], runtime_env["DOCKER_CONFIG"])

        child = SimpleNamespace(returncode=17, poll=lambda: 17)
        with patch("chain.shared_worker.sys.platform", "darwin"), \
             patch("chain.shared_worker.os.getppid", return_value=os.getpid()), \
             patch("chain.shared_worker.signal.signal"), \
             patch("chain.shared_worker.subprocess.Popen", return_value=child) as launch, \
             patch("chain.shared_worker._docker_stop") as stop, \
             patch("chain.shared_worker._docker_remove") as remove:
            self.assertEqual(_container_supervisor(worker.spec_path), 17)

        self.assertEqual(launch.call_args.kwargs["env"], pinned_env)
        self.assertEqual(stop.call_args.args[2], pinned_env)
        self.assertEqual(remove.call_args.args[2], pinned_env)
        self.assertFalse(worker.spec_path.exists())


@unittest.skipUnless(sys.platform in ("linux", "darwin") and shutil.which("docker"),
                     "local Docker integration test requires macOS or Linux and Docker")
class SharedContainerWorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            current_runner_supported("container", runtime="docker", image=IMAGE)
        except WorkerIsolationError as exc:
            raise unittest.SkipTest(str(exc))

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="shared-container-worker-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = make_repo(self.root / "worktree")
        self.output = self.root / "stage-output"
        self.output.mkdir()
        self.evidence = self.root / "sealed-evidence"
        self.evidence.mkdir()
        (self.evidence / "sealed.txt").write_text("fixture evidence\n", encoding="utf-8")

    def wait_for(self, path: Path, *, timeout: float = 15) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return
            time.sleep(0.02)
        self.fail(f"timed out waiting for {path}")

    def assert_container_removed(self, name: str, timeout: float = 12) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = run("docker", "inspect", name)
            if result.returncode:
                return
            time.sleep(0.05)
        self.fail(f"container {name} survived cleanup")

    def test_container_uses_private_mounts_and_checkpointable_workspace(self) -> None:
        provider_secret = "fixture-model-sentinel-do-not-log"
        publisher_secret = "fixture-publisher-secret"
        script = "import json, os, pathlib, time\npathlib.Path('/workspace/tracked.txt').write_text('container edit\\n')\npathlib.Path('/workspace/worker-ready').write_text('ready')\ngate = pathlib.Path('/workspace/continue')\ndeadline = time.monotonic() + 12\nwhile not gate.exists() and time.monotonic() < deadline:\n    time.sleep(.02)\npathlib.Path('/workspace/worker-ready').unlink(missing_ok=True)\ngate.unlink(missing_ok=True)\npathlib.Path('/writable/0/result.json').write_text(json.dumps({\n  'publisher': os.getenv('GH_TOKEN'),\n  'provider': os.getenv('OPENAI_API_KEY'),\n  'host_socket': pathlib.Path('/var/run/docker.sock').exists() or pathlib.Path('/run/docker.sock').exists(),\n  'host_gh': pathlib.Path('/home/worker/.config/gh/hosts.yml').exists(),\n  'evidence': pathlib.Path('/readonly/0/sealed.txt').read_text(),\n  'tracked': pathlib.Path('/workspace/tracked.txt').read_text()\n}))\nraise SystemExit(0 if gate.exists() is False else 4)"
        sandbox = isolated_command(
            ["/usr/local/bin/python3", "-c", script],
            self.workspace,
            {
                "GH_TOKEN": publisher_secret,
                "GITHUB_TOKEN": publisher_secret,
                "OPENAI_API_KEY": provider_secret,
                "DOCKER_HOST": "unix:///var/run/docker.sock",
                "HOME": "/host/home",
            },
            writable_paths=(self.output,),
            read_only_paths=(self.evidence,),
            cwd=self.workspace,
            workspace_writable=True,
            network=False,
            model_credentials=("OPENAI_API_KEY",),
            backend="container",
        )
        self.addCleanup(sandbox.close)
        log = self.root / "container.log"
        with log.open("wb") as stream:
            worker = start_container_worker(
                sandbox,
                runtime="docker",
                image=IMAGE,
                size="0.5",
                tools=("python3",),
                network="none",
                timeout=12,
                stdout=stream,
                stderr=stream,
            )
            self.wait_for(sandbox.workspace_root / "worker-ready")
            self.assertNotEqual(sandbox.workspace_root.resolve(), self.workspace.resolve())
            self.assertEqual(git(sandbox.workspace_root, "remote", "-v"), "")
            spec_text = worker.spec_path.read_text(encoding="utf-8")
            self.assertNotIn(provider_secret, spec_text)
            self.assertNotIn(provider_secret, " ".join(worker.process.args))
            self.assertNotIn(publisher_secret, spec_text)
            snapshot = capture_checkpoint(
                sandbox.workspace_root,
                repository="example-org/example-repo",
                resource=ResourceIdentity("example-org/example-repo", ResourceKind.ISSUE, 17),
                generation="container-entry-generation",
                run_id="container-entry-run",
                stage="BUILD",
                config_version="container-entry-config",
            )
            saved = run(
                "git", "-C", sandbox.workspace_root, "show",
                f"{snapshot.commit_oid}^2:tracked.txt", check=True,
            ).stdout
            self.assertEqual(saved, "container edit\n")
            (sandbox.workspace_root / "continue").write_text("go", encoding="utf-8")
            self.assertEqual(worker.wait(timeout=30), 0, log.read_text(errors="replace"))

        copied_result = sandbox.copied_path(self.output / "result.json")
        data = json.loads(copied_result.read_text(encoding="utf-8"))
        self.assertIsNone(data["publisher"])
        self.assertEqual(data["provider"], provider_secret)
        self.assertFalse(data["host_socket"])
        self.assertFalse(data["host_gh"])
        self.assertEqual(data["evidence"], "fixture evidence\n")
        self.assertEqual(data["tracked"], "container edit\n")
        sandbox.sync_git_workspace()
        self.assertEqual((self.workspace / "tracked.txt").read_text(), "container edit\n")
        sandbox.sync_back(writable_paths={self.output: ("result.json",)})
        self.assertEqual(json.loads((self.output / "result.json").read_text()), data)
        self.assert_container_removed(worker.container_name)

    def test_timeout_stops_and_removes_container(self) -> None:
        sandbox = isolated_command(
            ["/usr/local/bin/python3", "-c", "import time; time.sleep(60)"],
            self.workspace,
            {},
            cwd=self.workspace,
            workspace_writable=True,
            backend="container",
        )
        self.addCleanup(sandbox.close)
        worker = start_container_worker(
            sandbox, runtime="docker", image=IMAGE, network="none", timeout=1,
        )
        self.assertEqual(worker.wait(timeout=25), 124)
        self.assert_container_removed(worker.container_name)

    def test_controller_death_stops_and_removes_container(self) -> None:
        ready = self.root / "controller-ready.json"
        controller_script = "\n".join((
            "import sys",
            f"sys.path.insert(0, {str(ROOT)!r})",
            "from chain.atomic import write_json_atomic",
            "from chain.shared_worker import isolated_command, start_container_worker",
            f"workspace = {str(self.workspace)!r}",
            "sandbox = isolated_command(['/usr/local/bin/python3', '-c',",
            "  'import pathlib,time; pathlib.Path(\"/workspace/controller-ready\").write_text(\"ready\"); time.sleep(90)'],",
            "  workspace, {}, cwd=workspace, workspace_writable=True, backend='container')",
            "worker = start_container_worker(sandbox, runtime='docker', image=" + repr(IMAGE) + ", network='none', timeout=120)",
            f"write_json_atomic({str(ready)!r}, {{'name':worker.container_name,'pid':worker.pid,'workspace':str(sandbox.workspace_root)}})",
            "worker.wait()",
        ))
        controller = subprocess.Popen(
            [sys.executable, "-B", "-c", controller_script],
            env={"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                 "HOME": os.environ.get("HOME", str(Path.home()))},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.wait_for(ready)
            state = json.loads(ready.read_text(encoding="utf-8"))
            self.wait_for(Path(state["workspace"]) / "controller-ready")
            self.assertEqual(run("docker", "inspect", state["name"]).returncode, 0)
            controller.kill()
            controller.wait(timeout=120)
            self.assert_container_removed(state["name"], timeout=20)
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.wait(timeout=120)
            stderr = controller.stderr.read() if controller.stderr else ""
            if controller.stderr:
                controller.stderr.close()
            if controller.returncode not in (-9, 0, None) and stderr:
                self.fail(f"controller fixture failed: {stderr}")


if __name__ == "__main__":
    unittest.main()
