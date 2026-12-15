"""Opt-in container egress profiles deny unsafe destinations without leaking credentials."""

from __future__ import annotations

import importlib
import io
import pathlib
import socket
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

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
            thread.join(timeout=2)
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


if __name__ == "__main__":
    unittest.main()
