"""#744: the official MCP client works through the gateway's MCP server, the real service and a GitHub on localhost.

The client and the server need the `mcp` package, which the kit itself never has. Without it these tests are skipped. To run
them, use a Python that has what chain/gateway-requirements.txt names (docs/OPERATOR.md, "GitHub for agents")."""
import asyncio
import importlib.metadata
import json
import re
import sys
import time
import unittest

from fake_github_rest import ROOT, FakeGitHub, Host

NEEDED = re.search(r"^mcp==(\S+)", (ROOT / "chain" / "gateway-requirements.txt").read_text(), re.MULTILINE)[1]
try:
    FOUND = importlib.metadata.version("mcp")
except importlib.metadata.PackageNotFoundError:
    FOUND = "none"


@unittest.skipUnless(FOUND == NEEDED, f"needs the package mcp {NEEDED}, this Python has {FOUND}: run this file with a Python "
                                      "that has what chain/gateway-requirements.txt names")
class McpClient(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.host = Host(self.github, tuning={"gh_wait_max_seconds": 60})
        self.addCleanup(self.host.close)
        self.assertEqual(self.host.gateway("start").returncode, 0)
        (self.host.sock.parent / "venv").symlink_to(sys.prefix)  # what `install` makes: an environment that has mcp

    def talk(self, work, *more, agent="reviewer"):
        """work(client) with the official client, started the way an agent's MCP configuration starts it: without a token."""
        from mcp import Client, StdioServerParameters
        server = StdioServerParameters(command=sys.executable, env=self.host.agent_env, args=[
            "-B", str(ROOT / "bin" / "pr-chain-gateway"), "mcp", "--agent", agent, "--socket", str(self.host.sock), *more])

        async def go():
            async with Client(server) as client:
                return await work(client)
        return asyncio.run(asyncio.wait_for(go(), 60))

    def test_it_lists_the_tools_and_reads_an_issue(self):
        async def work(client):
            return await client.list_tools(), await client.call_tool("read_issue", {"number": 7})
        tools, issue = self.talk(work)
        self.assertLessEqual({"read_issue", "read_pull_request", "read_checks", "read_changed_files", "read_comments"},
                             {tool.name for tool in tools.tools})
        self.assertFalse(issue.is_error)
        self.assertEqual(json.loads(issue.content[0].text)["title"], "Title 7")
        self.assertIn("agent reviewer: last hour read_issue 1", self.host.run("pr-chain", "status").stdout)

    def test_the_lines_install_prints_start_a_server_that_works(self):
        (self.host.sock.parent / "installed").write_text((ROOT / "chain" / "gateway-requirements.txt").read_text())
        printed = self.host.gateway("install").stdout
        lines = json.JSONDecoder().raw_decode(printed[printed.index("{"):])[0]["mcpServers"]["pr-chain-github"]
        from mcp import Client, StdioServerParameters

        async def go():
            async with Client(StdioServerParameters(**lines, env=self.host.agent_env)) as client:
                return await client.call_tool("read_issue", {"number": 7})
        self.assertFalse(asyncio.run(asyncio.wait_for(go(), 60)).is_error)

    def test_a_client_that_gives_up_on_a_comment_in_line_can_trust_that_it_is_not_sent(self):
        folder = self.host.home / "s" / "gh-limit"
        folder.mkdir(parents=True, exist_ok=True)

        async def work(client):
            (folder / "chainbot.core.json").write_text(json.dumps({"blocked_until": time.time() + 3, "kind": "secondary"}))
            with self.assertRaises(Exception) as gave_up:
                await client.call_tool("add_comment", {"number": 7, "body": "too late"}, read_timeout_seconds=0.5)
            self.assertIn("imed out", str(gave_up.exception))
            await asyncio.sleep(4)  # the pause is over; the client is still there
            return await client.call_tool("read_comments", {"number": 7})
        self.assertEqual(json.loads(self.talk(work).content[0].text)["total"], 1)

    def test_the_client_knows_which_tools_only_read(self):
        async def work(client):
            return await client.list_tools()
        only_read = {tool.name: tool.annotations and tool.annotations.read_only_hint for tool in self.talk(work).tools}
        self.assertEqual({name for name, reads in only_read.items() if not reads}, {"add_comment", "add_label"})

    def test_a_merge_and_another_repository_are_refused(self):
        async def work(client):
            return (await client.call_tool("merge_pull_request", {"number": 8}),
                    await client.call_tool("read_issue", {"number": 7, "repo": "someone/else"}))
        merge, other = self.talk(work)
        self.assertTrue(merge.is_error and other.is_error)
        self.assertIn("merges", merge.content[0].text)
        self.assertIn("someone/else", other.content[0].text)
        self.assertEqual(self.github.calls, [])

    def test_it_reads_an_issue_and_writes_a_comment_and_both_show_under_the_agent_s_name(self):
        async def work(client):
            return (await client.call_tool("read_issue", {"number": 7}), await client.call_tool("add_comment", {"number": 7, "body": "Hi"}),
                    await client.call_tool("add_comment", {"number": 8, "body": "Elsewhere"}))
        read, wrote, elsewhere = self.talk(work, "--only", "7", agent="fixer-7")
        self.assertFalse(read.is_error or wrote.is_error)
        self.assertTrue(elsewhere.is_error)
        self.assertEqual([c["body"] for c in self.github.comments[7]][1:], ["<!-- agent-note -->\nHi"])
        self.assertIn("agent fixer-7: last hour add_comment 1, read_issue 1", self.host.run("pr-chain", "status").stdout)

    def test_a_service_that_is_down_is_named_with_the_command_that_starts_it(self):
        self.assertEqual(self.host.gateway("stop").returncode, 0)

        async def work(client):
            return await client.list_tools(), await client.call_tool("read_issue", {"number": 7})
        tools, answer = self.talk(work)
        self.assertTrue(tools.tools)
        self.assertTrue(answer.is_error)
        self.assertIn("not running", answer.content[0].text)
        self.assertIn("pr-chain gateway start", answer.content[0].text)
        self.assertEqual(self.github.calls, [])


if __name__ == "__main__":
    unittest.main()
