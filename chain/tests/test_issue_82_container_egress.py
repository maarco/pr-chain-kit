"""Opt-in container egress profiles deny unsafe destinations without leaking credentials."""

from __future__ import annotations

import errno
import importlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
for import_path in (str(ROOT), str(ROOT / "chain")):
    if import_path not in sys.path:
        sys.path.insert(0, import_path)

config = importlib.import_module("config")
runners = importlib.import_module("runners")
shared_worker = importlib.import_module("chain.shared_worker")


class ContainerEgressProfileTest(unittest.TestCase):
    def test_profile_allowlist_is_validated_and_normalized(self) -> None:
        profiles = config._sandbox_profiles({
            "build": {"egress_allowlist": ["API.Example.com", "packages.example.org", "bücher.example"]},
        })
        self.assertEqual(profiles["build"]["egress_allowlist"],
                         ("api.example.com", "packages.example.org", "xn--bcher-kva.example"))
        self.assertIsNone(config._sandbox_profiles({"legacy": {}})["legacy"]["egress_allowlist"])
        self.assertEqual(config._sandbox_profiles({"closed": {"egress_allowlist": []}})["closed"]["egress_allowlist"], ())
        with self.assertRaisesRegex(SystemExit, "egress_allowlist"):
            config._sandbox_profiles({"unsafe": {"egress_allowlist": ["169.254.169.254"]}})

    def test_egress_profile_needs_container_runner_at_load(self) -> None:
        profiles = {"build": {"egress_allowlist": ["api.example.com"]}}
        with self.assertRaisesRegex(SystemExit, r"\[runner\]\.type"):
            config._sandbox_profiles(profiles, runner_type="local")
        self.assertIn("build", config._sandbox_profiles(profiles, runner_type="container"))

    def test_egress_profile_rejects_network_false_at_load(self) -> None:
        with self.assertRaisesRegex(SystemExit, "network = false"):
            config._sandbox_profiles({"build": {"network": False, "egress_allowlist": ["api.example.com"]}},
                                     runner_type="container")
        closed = config._sandbox_profiles({"deny": {"network": False, "egress_allowlist": []}},
                                          runner_type="container")
        self.assertFalse(closed["deny"]["network"])

    def test_egress_profile_can_mount_a_reviewer_workspace_readonly(self) -> None:
        commands = []

        def fake_run(args, **_kwargs):
            command = list(map(str, args))
            commands.append(command)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        workspace = pathlib.Path.cwd()
        with patch.object(runners.subprocess, "run", side_effect=fake_run):
            runner = runners.ContainerRunner(runners.RunnerTemplate("agent:latest"))
            runner.run(["agent"], workspace, {"PATH": "/bin"}, 1,
                       egress_allowlist=(), workspace_read_only=True)
        worker = next(command for command in commands
                      if command[1:2] == ["run"] and command[-1:] == ["agent"])
        self.assertEqual(worker[worker.index("--volume") + 1], f"{workspace}:/workspace:ro")

    def test_shared_container_worker_uses_proxy_and_dns_sink(self) -> None:
        sandbox = SimpleNamespace(backend="container", _inside_cwd="/workspace", mounts=(),
                                  env={"PATH": "/usr/bin"}, command=["agent"])
        args = shared_worker._container_run_args(
            sandbox, runtime="docker", image="agent:latest", size="default", tools=(), network="isolated",
            name="worker", parent_pid=123, proxy_url="http://pr-chain-egress-proxy:3128",
        )
        self.assertEqual(args[args.index("--dns") + 1], "127.0.0.1")
        self.assertIn("--env", args)
        self.assertIn("HTTPS_PROXY=http://pr-chain-egress-proxy:3128", args)
        self.assertIn("NO_PROXY=", args)

    def test_egress_profile_uses_proxy_network_and_does_not_forward_credentials(self) -> None:
        commands = []
        logs = io.StringIO()

        def fake_run(args, **_kwargs):
            command = list(map(str, args))
            commands.append(command)
            output = "blocked egress host=denied.example port=443 reason=host-not-allowlisted\n" \
                if command[1:2] == ["logs"] else "fixture\n"
            return SimpleNamespace(returncode=0, stdout=output, stderr="")

        with patch.object(runners.subprocess, "run", side_effect=fake_run):
            runner = runners.ContainerRunner(runners.RunnerTemplate("agent:latest"))
            runner.run(
                ["agent"], pathlib.Path("."),
                {"PATH": "/bin", "OPENAI_API_KEY": "fixture-long-lived-key"}, 1,
                stderr=logs, egress_allowlist=("api.example.com",),
            )

        self.assertTrue(any(command[1:3] == ["network", "create"] and "--internal" in command
                            for command in commands))
        network_create = next(command for command in commands if command[1:3] == ["network", "create"])
        self.assertIn("com.docker.network.bridge.gateway_mode_ipv4=isolated", network_create)
        self.assertIn("com.docker.network.bridge.gateway_mode_ipv6=isolated", network_create)
        self.assertTrue(any(command[1:3] == ["network", "connect"] for command in commands))
        worker = next(command for command in commands
                      if command[1:2] == ["run"] and command[-1:] == ["agent"])
        self.assertIn("--network", worker)
        self.assertTrue(worker[worker.index("--network") + 1].startswith("pr-chain-egress-"))
        self.assertEqual(worker[worker.index("--dns") + 1], "127.0.0.1")
        self.assertIn("HTTPS_PROXY=http://pr-chain-egress-proxy:3128", worker)
        self.assertNotIn("OPENAI_API_KEY=fixture-long-lived-key", worker)
        self.assertNotIn("fixture-long-lived-key", " ".join(" ".join(command) for command in commands))
        self.assertIn("blocked egress host=denied.example", logs.getvalue())


class EgressProxyTest(unittest.TestCase):
    def _request(self, *, allowlist, authority, resolver=None):
        proxy = importlib.import_module("egress_proxy")
        logs = io.StringIO()
        server = proxy.make_server("127.0.0.1", 0, allowlist, resolver=resolver, log_stream=logs)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with socket.create_connection(server.server_address, timeout=2) as client:
                client.sendall(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
                response = client.recv(4096).decode("ascii", "replace")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=120)
        return response, logs.getvalue()

    def test_denied_host_is_logged(self) -> None:
        response, logs = self._request(allowlist=(), authority="denied.example:443")
        self.assertIn("403", response)
        self.assertIn("host-not-allowlisted", logs)

    def test_allowed_hostname_resolving_to_metadata_is_blocked_and_logged(self) -> None:
        def metadata_dns(_host, _port, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

        response, logs = self._request(
            allowlist=("api.example.com",), authority="api.example.com:443", resolver=metadata_dns,
        )
        self.assertIn("403", response)
        self.assertIn("non-public-address", logs)

    def test_allowed_hostname_resolving_to_private_range_is_blocked(self) -> None:
        def private_dns(_host, _port, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.3.2.1", 443))]

        response, logs = self._request(
            allowlist=("api.example.com",), authority="api.example.com:443", resolver=private_dns,
        )
        self.assertIn("403", response)
        self.assertIn("non-public-address", logs)

    def test_allowed_public_address_passes_destination_check(self) -> None:
        proxy = importlib.import_module("egress_proxy")

        def public_dns(_host, _port, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        addresses = proxy.authorize_destination(
            "api.example.com", 443, ("api.example.com",), resolver=public_dns,
        )
        self.assertEqual(addresses[0][4][0], "93.184.216.34")


def client_hello(server_name=None, *, extra_extensions=b""):
    """A minimal ClientHello record; server_name None leaves out the server_name extension."""
    extensions = extra_extensions
    if server_name is not None:
        name = server_name.encode("ascii")
        entry = b"\x00" + len(name).to_bytes(2, "big") + name
        server_name_list = len(entry).to_bytes(2, "big") + entry
        extensions = b"\x00\x00" + len(server_name_list).to_bytes(2, "big") + server_name_list + extensions
    body = (b"\x03\x03" + bytes(32) + b"\x00"  # legacy_version, random, empty legacy_session_id
            + b"\x00\x02\x13\x01"                # one cipher suite
            + b"\x01\x00"                        # null compression
            + len(extensions).to_bytes(2, "big") + extensions)
    handshake = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + len(handshake).to_bytes(2, "big") + handshake


class SniTunnelTest(unittest.TestCase):
    """A CONNECT tunnel to an allowlisted host forwards bytes only when the TLS server name is that host."""

    def _tunnel(self, first_bytes):
        proxy = importlib.import_module("egress_proxy")
        upstream = socket.socket()
        upstream.bind(("127.0.0.1", 0))
        upstream.listen(1)
        upstream.settimeout(5)
        received = []

        def serve():
            try:
                conn, _ = upstream.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                data = b""
                while True:
                    try:
                        chunk = conn.recv(4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    data += chunk
                received.append(data)

        port = upstream.getsockname()[1]
        serving_upstream = threading.Thread(target=serve, daemon=True)
        serving_upstream.start()

        def resolver(_host, _port, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

        logs = io.StringIO()
        server = proxy.make_server("127.0.0.1", 0, ("api.example.com",), resolver=resolver, log_stream=logs)
        crashes = []
        server.handle_error = lambda _request, _address: crashes.append(sys.exc_info()[1])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(proxy, "_public_address", return_value=True), \
                    socket.create_connection(server.server_address, timeout=5) as client:
                client.sendall(b"CONNECT api.example.com:443 HTTP/1.1\r\nHost: api.example.com:443\r\n\r\n")
                status = client.recv(4096).split(b"\r\n", 1)[0]
                client.sendall(first_bytes)
                try:
                    client.shutdown(socket.SHUT_WR)
                    client.recv(4096)
                except OSError as closed:  # the proxy may close a denied tunnel first; macOS then refuses both calls
                    if closed.errno != errno.ENOTCONN:
                        raise
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=120)
            serving_upstream.join(timeout=120)
            upstream.close()
        self.assertEqual(crashes, [], "the proxy crashed while it handled the connection")
        return status, (received[0] if received else None), logs.getvalue()

    def test_tunnel_forwards_nothing_when_server_name_is_another_host(self) -> None:
        status, upstream, logs = self._tunnel(client_hello("evil.example.net"))
        self.assertIn(b"200", status)
        self.assertEqual(upstream, b"")
        self.assertIn("sni-mismatch", logs)

    def test_tunnel_forwards_the_client_hello_when_server_name_matches(self) -> None:
        record = client_hello("API.Example.com")
        _status, upstream, logs = self._tunnel(record)
        self.assertEqual(upstream, record)
        self.assertNotIn("blocked-egress", logs)

    def test_tunnel_denies_plain_http_bytes_after_connect(self) -> None:
        _status, upstream, logs = self._tunnel(b"GET / HTTP/1.1\r\nHost: api.example.com\r\n\r\n")
        self.assertEqual(upstream, b"")
        self.assertIn("client-hello-invalid", logs)

    def test_tunnel_denies_client_hello_without_server_name(self) -> None:
        _status, upstream, logs = self._tunnel(client_hello(None))
        self.assertEqual(upstream, b"")
        self.assertIn("sni-missing", logs)

    def test_tunnel_denies_encrypted_client_hello(self) -> None:
        _status, upstream, logs = self._tunnel(client_hello("api.example.com", extra_extensions=b"\xfe\x0d\x00\x00"))
        self.assertEqual(upstream, b"")
        self.assertIn("client-hello-invalid", logs)


def _write_fake_docker(directory, fail=""):
    """A docker CLI stand-in: it logs each call, answers the verification calls and can fail network connect."""
    log = directory / "docker.log"
    script = directory / "docker"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"LOG = {str(log)!r}\n"
        f"FAIL = {fail!r}\n"
        "args = sys.argv[1:]\n"
        "with open(LOG, 'a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps(args) + '\\n')\n"
        "if FAIL == 'network-connect' and args[:2] == ['network', 'connect']:\n"
        "    sys.stderr.write('fixture network connect failure')\n"
        "    raise SystemExit(1)\n"
        "if args[:1] == ['info']:\n"
        "    print('linux')\n"
        "elif args[:2] == ['image', 'inspect']:\n"
        "    print('sha256:fixture')\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return log


def _docker_calls(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _supervisor_stub():
    """Keep the worker supervisor from launching; every other process still runs for real."""
    real_popen = subprocess.Popen

    def popen(args, **kwargs):
        if "--container-supervisor" in args:
            return SimpleNamespace(pid=4321, poll=lambda: None)
        return real_popen(args, **kwargs)

    return patch("chain.shared_worker.subprocess.Popen", side_effect=popen)


class ContainerEgressWorkerTest(unittest.TestCase):
    def _setup(self, directory, fail=""):
        log = _write_fake_docker(directory, fail)
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(str(directory / "d"))
        env = {"PATH": f"{directory}{os.pathsep}/usr/bin:/bin", "HOME": str(directory),
               "DOCKER_HOST": f"unix://{directory / 'd'}"}
        sandbox = SimpleNamespace(
            backend="container", root=directory, _inside_cwd="/workspace", command=["agent"], mounts=(),
            env={"PATH": "/usr/bin", "ANTHROPIC_API_KEY": "fixture-model-credential"},
        )
        return log, env, sandbox

    def test_egress_worker_uses_internal_network_proxy_env_and_no_model_credentials(self) -> None:
        with tempfile.TemporaryDirectory(prefix="egress-worker-") as temp:
            directory = pathlib.Path(temp)
            log, env, sandbox = self._setup(directory)
            with patch.dict(os.environ, env), _supervisor_stub():
                os.environ.pop("DOCKER_CONTEXT", None)
                worker = shared_worker.start_container_worker(
                    sandbox, runtime="docker", image="agent:latest", network="bridge",
                    egress_allowlist=("api.example.com",),
                )
            calls = _docker_calls(log)
            spec = json.loads(worker.spec_path.read_text(encoding="utf-8"))
            argv = spec["argv"]
            network_create = next(call for call in calls if call[:2] == ["network", "create"])
            self.assertIn("--internal", network_create)
            self.assertEqual(argv[argv.index("--network") + 1], spec["egress_network"])
            self.assertTrue(spec["egress_network"].startswith("pr-chain-egress-"))
            self.assertEqual(argv[argv.index("--dns") + 1], "127.0.0.1")
            self.assertIn("HTTPS_PROXY=http://pr-chain-egress-proxy:3128", argv)
            for arg in argv:
                name, _, value = arg.partition("=")
                if name.upper().endswith("PROXY"):
                    self.assertIn(value, ("", "http://pr-chain-egress-proxy:3128"), arg)
            everything = json.dumps(argv) + json.dumps(calls) + worker.spec_path.read_text(encoding="utf-8")
            self.assertNotIn("ANTHROPIC_API_KEY", everything)
            self.assertNotIn("fixture-model-credential", everything)

    def test_failed_egress_start_removes_its_proxy_and_network(self) -> None:
        with tempfile.TemporaryDirectory(prefix="egress-worker-") as temp:
            directory = pathlib.Path(temp)
            log, env, sandbox = self._setup(directory, fail="network-connect")
            with patch.dict(os.environ, env), _supervisor_stub():
                os.environ.pop("DOCKER_CONTEXT", None)
                with self.assertRaises(RuntimeError):
                    shared_worker.start_container_worker(
                        sandbox, runtime="docker", image="agent:latest", network="bridge",
                        egress_allowlist=("api.example.com",),
                    )
            calls = _docker_calls(log)
            network = next(call[-1] for call in calls if call[:2] == ["network", "create"])
            proxy = next(call[call.index("--name") + 1] for call in calls
                         if call[:1] == ["run"] and "--name" in call
                         and call[call.index("--name") + 1].startswith("pr-chain-egress-proxy-"))
            self.assertIn(["rm", "-f", proxy], calls)
            self.assertIn(["network", "rm", network], calls)


    def test_egress_worker_docker_args_carry_no_model_credential_name_or_value(self) -> None:
        names = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY",
                 "AZURE_OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
                 "MISTRAL_API_KEY", "COHERE_API_KEY")
        with tempfile.TemporaryDirectory(prefix="egress-worker-") as temp:
            directory = pathlib.Path(temp)
            log, env, sandbox = self._setup(directory)
            sandbox.env = {"PATH": "/usr/bin", **{name: f"fixture-{name.lower()}" for name in names}}
            with patch.dict(os.environ, env), _supervisor_stub():
                os.environ.pop("DOCKER_CONTEXT", None)
                worker = shared_worker.start_container_worker(
                    sandbox, runtime="docker", image="agent:latest", network="bridge",
                    egress_allowlist=("api.example.com",),
                )
            argv = json.loads(worker.spec_path.read_text(encoding="utf-8"))["argv"]
            everything = json.dumps(argv) + json.dumps(_docker_calls(log))
            for name in names:
                self.assertFalse(any(arg.partition("=")[0] == name for arg in argv), name)
                self.assertNotIn(f"fixture-{name.lower()}", everything, name)


class EgressModelRefusalTest(unittest.TestCase):
    """An egress profile refuses an agent stage whose model needs a credential, before any worker starts."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        loader = importlib.machinery.SourceFileLoader("prchain_egress_refusal_test", str(ROOT / "bin" / "pr-chain"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.pc)

    def test_egress_profile_refuses_agent_stage_that_needs_a_model_credential(self) -> None:
        pc = self.pc
        profile = {"name": "build-egress", "egress_allowlist": ("api.example.com",)}
        cfg = SimpleNamespace(
            runner={"type": "container", "image": "agent:latest"}, supervised_controls=False,
            recover_runs=False, compute_enabled=False, agent_env=[], env_allowlist=None,
        )
        with tempfile.TemporaryDirectory(prefix="egress-refusal-") as temp:
            root = pathlib.Path(temp)
            workspace = root / "worktree"
            workspace.mkdir()
            subprocess.run(["git", "-C", str(workspace), "init", "-q"], check=True)
            outdir = root / "stage"
            outdir.mkdir()
            brief = outdir / "brief.md"
            brief.write_text("fixture task\n", encoding="utf-8")
            with patch.object(pc, "CFG", cfg), patch.object(pc, "cfg_snapshot", return_value={}), \
                    patch.object(pc, "runner", return_value=("claude", "fixture-model")), \
                    patch.object(pc, "kind_for_model", return_value="claude"), \
                    patch.object(pc, "provider_for_model", return_value=("anthropic", None)), \
                    patch.object(pc, "agent_cmd", return_value=[sys.executable, "-c", "pass"]), \
                    patch.object(pc, "ledger", return_value=None), \
                    patch("shared_worker.current_runner_supported"), \
                    patch("shared_worker.start_container_worker") as start:
                result = pc._run_shared_agent(
                    "build", "claude-fixture", brief, workspace, outdir, 7, None, profile,
                    {"PATH": "/usr/bin"}, "fixture prompt",
                )
        start.assert_not_called()
        self.assertEqual(result["rc"], 125)
        self.assertEqual(
            result["sandbox_error"],
            "sandbox profile build-egress uses egress_allowlist, which carries no model credentials; "
            "use it only for command stages",
        )


    def test_expired_or_revoked_oauth_token_counts_as_a_model_auth_failure(self) -> None:
        # Without this, a cmd: stage on an egress profile hides the profile hint behind a generic failure.
        for text in ("Error: OAuth token has expired", "access token revoked", "Invalid API key"):
            with self.subTest(text=text):
                self.assertTrue(self.pc._model_auth_failed(1, text))
        self.assertFalse(self.pc._model_auth_failed(0, "OAuth token has expired"))
        self.assertFalse(self.pc._model_auth_failed(1, "tests failed"))

if __name__ == "__main__":
    unittest.main()
