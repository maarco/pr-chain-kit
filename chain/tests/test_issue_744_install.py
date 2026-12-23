"""#744: `pr-chain gateway install` makes an environment of its own for the MCP server. The kit has no dependency: nothing it
runs imports the package, and an install that fails changes nothing else. Offline: pip gets small stand-ins for the packages."""
import json
import pathlib
import re
import sys
import tempfile
import tomllib
import unittest
import zipfile

from fake_github_rest import ROOT, FakeGitHub, Host

PINNED = [line for line in (ROOT / "chain/gateway-requirements.txt").read_text().splitlines() if line and not line.startswith("#")]


def wheels(folder):
    for name, version in (line.split("==") for line in PINNED):
        name = name.replace("-", "_")
        with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as z:
            for module in ("__init__", "server/__init__", "server/stdio", "server/lowlevel"):
                z.writestr(f"{name.lower()}/{module}.py", "")
            info = f"{name}-{version}.dist-info"
            z.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nRequires-Dist: not-pinned-anywhere\n")
            z.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            z.writestr(f"{info}/RECORD", "")


class Install(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.host = Host(self.github)
        self.addCleanup(self.host.close)
        packages = tempfile.TemporaryDirectory(prefix="g744-wheels-")
        self.addCleanup(packages.cleanup)
        self.packages = pathlib.Path(packages.name)
        self.offline = {"PIP_NO_INDEX": "1", "PIP_FIND_LINKS": packages.name, "PIP_CONFIG_FILE": "/dev/null"}

    def test_it_makes_its_own_environment_prints_what_an_agent_needs_and_goes_away_again(self):
        wheels(self.packages)
        before = sorted(p.name for p in pathlib.Path(sys.prefix).rglob("site-packages/*"))
        done = self.host.gateway("install", **self.offline)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(p.name for p in pathlib.Path(sys.prefix).rglob("site-packages/*")), before)
        folder = self.host.sock.parent
        self.assertTrue(list((folder / "venv").glob("lib/python*/site-packages/mcp/__init__.py")))
        claude = json.JSONDecoder().raw_decode(done.stdout[done.stdout.index("{"):])[0]["mcpServers"]["pr-chain-github"]
        codex = tomllib.loads(done.stdout[done.stdout.index("[mcp_servers"):].split("\n\n")[0])["mcp_servers"]["pr-chain-github"]
        self.assertEqual((codex["command"], codex["args"]), (claude["command"], claude["args"]))
        self.assertTrue(pathlib.Path(claude["command"]).is_absolute() and pathlib.Path(claude["command"]).exists())
        self.assertEqual(claude["args"][-4:], ["--agent", "NAME", "--socket", str(self.host.sock)])
        self.assertNotIn("ghp_", done.stdout)

        again = self.host.gateway("install", PIP_NO_INDEX="1", PIP_FIND_LINKS="/nowhere")  # nothing to fetch: only the lines
        self.assertEqual((again.returncode, claude["command"] in again.stdout), (0, True), again.stderr)
        self.assertEqual(self.host.gateway("start").returncode, 0)
        self.assertNotIn("gateway install", self.host.gateway("status").stdout)
        gone = self.host.gateway("uninstall")
        self.assertEqual(gone.returncode, 0, gone.stderr)
        self.assertFalse(folder.exists())
        self.assertEqual(self.host.gateway("status").returncode, 1)
        self.assertEqual(self.host.gateway("uninstall").returncode, 0)

    def test_an_install_that_fails_says_why_leaves_nothing_half_made_and_the_service_works(self):
        failed = self.host.gateway("install", **self.offline)  # no package anywhere
        self.assertNotEqual(failed.returncode, 0)
        self.assertRegex(failed.stderr, "No matching distribution|Could not find a version")
        self.assertFalse((self.host.sock.parent / "venv").exists())
        self.assertEqual(self.host.gateway("start").returncode, 0)
        self.assertIn("result", self.host.ask("read_issue", number=7))
        server = self.host.gateway("mcp", "--agent", "a", "--socket", str(self.host.sock))
        self.assertNotEqual(server.returncode, 0)
        self.assertIn("pr-chain gateway install", server.stderr)

    def test_every_version_is_exact_and_the_kit_itself_needs_none_of_them(self):
        self.assertIn("mcp==2.4.1", PINNED)
        self.assertEqual([line for line in PINNED if not re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][0-9a-z.]*", line)], [])
        self.assertEqual(tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"], [])
        code = [p for folder in ("bin", "chain", "pr_chain_kit", "agent-kit") for p in (ROOT / folder).glob("*") if p.is_file()]
        users = {p.name for p in code if re.search(r"^\s*(?:from|import) (?:mcp|gateway_mcp)\b", p.read_text(errors="replace"), re.MULTILINE)}
        self.assertEqual(users, {"gateway_mcp.py"})


if __name__ == "__main__":
    unittest.main()
