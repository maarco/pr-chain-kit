"""#744: what an agent may not do through the gateway is refused in the service itself, before anything goes to GitHub, with a
sentence that says why and what to do instead. What an agent sends is never trusted."""
import json
import unittest

from fake_github_rest import REPO, FakeGitHub, Host


class Refusals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.github = FakeGitHub()
        cls.host = Host(cls.github, repos=["example-org/second"])
        cls.addClassCleanup(cls.host.close)
        started = cls.host.gateway("start")
        assert started.returncode == 0, started.stdout + started.stderr

    def refused(self, tool, *says, **args):
        """The refusal's text, after checking that GitHub heard nothing."""
        before = len(self.github.calls)
        answer = self.host.ask(tool, **args)
        self.assertNotIn("result", answer, (tool, args))
        for text in says:
            self.assertIn(text, answer["error"], (tool, args))
        self.assertEqual(len(self.github.calls), before, (tool, args))
        return answer["error"]

    def test_everything_that_is_not_on_the_list_is_refused_with_a_reason_and_a_way_on(self):
        for tool, reason in {
                "merge_pull_request": "merges", "enable_auto_merge": "merges", "approve_pull_request": "approval",
                "submit_pull_request_review": "approval", "dismiss_review": "approval", "close_issue": "close", "reopen_issue": "close",
                "delete_comment": "delete", "remove_label": "delete", "push_files": "worktree", "create_branch": "worktree",
                "create_or_update_file": "worktree", "update_repository_settings": "settings", "set_secret": "secrets",
                "run_workflow": "workflows", "create_release": "releases", "add_collaborator": "settings",
                "transfer_repository": "not on the list", "gh": "not on the list", "read_issue ": "not on the list"}.items():
            self.refused(tool, reason, "add_comment", number=8)

    def test_a_name_that_is_no_text_is_refused_too(self):
        for tool in ("", None, 7, ["read_issue"], {"read_issue": 1}, "x" * 5000):
            self.assertLess(len(self.refused(tool, "not on the list", number=7)), 1000)

    def test_another_repository_is_refused_with_the_ones_that_work(self):
        for repo in ("someone/else", REPO + "/../../someone/else", "../" + REPO, REPO + "?a=b", "-X", "", 7, [REPO], REPO + "\n"):
            self.refused("read_issue", REPO, "example-org/second", number=7, repo=repo)

    def test_every_configured_repository_works_however_it_is_spelled(self):
        self.assertEqual(self.host.ask("read_issue", number=7, repo=REPO.upper())["result"]["number"], 7)
        self.assertIn("has no such", self.host.ask("read_issue", number=7, repo="example-org/second")["error"])
        self.assertIn("repos/example-org/second/issues/7", self.github.calls[-1]["args"])

    def test_a_number_is_a_number(self):
        for number in ("7", "7/comments", "--hostname=evil", 7.5, True, 0, -1, 10 ** 12, [7], {"n": 7}, None, float("nan")):
            self.refused("read_issue", "number", "whole number", number=number)

    def test_an_argument_that_is_missing_unknown_or_out_of_range_is_named(self):
        self.refused("read_issue", "number")
        self.refused("read_issue", "hostname", number=7, hostname="evil.example")
        self.refused("list_issues", "state", state="open&per_page=1")
        for limit in (0, 101, "5", 2.0):
            self.refused("list_issues", "limit", limit=limit)

    def test_a_value_left_empty_counts_as_left_out(self):
        self.assertIn("result", self.host.ask("list_issues", state=None, limit=None, repo=None))

    def test_an_agent_s_name_is_checked_and_never_goes_first(self):
        import gh_line
        for agent in ("", "a b", "a\nb", "../a", "x" * 41, None, 7):
            self.refused("read_issue", "name", agent=agent, number=7)
        self.assertIn("result", self.host.ask("read_issue", agent="land_pr.py", number=7))
        self.assertIn("agent land_pr.py: last hour", self.host.run("pr-chain", "status").stdout)
        self.assertEqual(gh_line.describe(["api", "x"], "core", "agent:land_pr.py", "read_issue").rank, gh_line.NORMAL)

    def test_a_request_that_is_too_long_is_refused(self):
        with self.host.connect(json.dumps({"agent": "a", "tool": "read_issue", "args": {"number": "7" * (1 << 20)}})) as s:
            self.assertIn("1 MB", json.loads(s.makefile("rb").readline())["error"])


if __name__ == "__main__":
    unittest.main()
