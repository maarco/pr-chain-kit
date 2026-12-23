"""#744: an agent without a token reads GitHub through the gateway service, and each call waits in the host's one line."""
import json
import stat
import unittest

from fake_github_rest import REPO, SHA, FakeGitHub, Host


class Reads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.github = FakeGitHub()
        cls.host = Host(cls.github)
        cls.addClassCleanup(cls.host.close)
        started = cls.host.gateway("start")
        assert started.returncode == 0, started.stdout + started.stderr

    def test_one_issue_is_read_and_the_line_counts_it_under_the_agent_s_name(self):
        answer = self.host.ask("read_issue", agent="first-reader", number=7)
        self.assertEqual({k: answer["result"][k] for k in ("number", "title", "state", "labels", "body")},
                         {"number": 7, "title": "Title 7", "state": "open", "labels": ["bug"], "body": "Body of 7"})
        status = self.host.run("pr-chain", "status")
        self.assertIn("GitHub chainbot agent first-reader: last hour read_issue 1", status.stdout, status.stderr)

    def test_every_kind_of_read(self):
        ask = self.host.ask
        self.assertEqual([i["number"] for i in ask("list_issues")["result"]], [7])
        self.assertEqual([p["number"] for p in ask("list_pull_requests", state="all", limit=5)["result"]], [8])
        self.assertEqual(ask("read_pull_request", number=8, repo=REPO)["result"]["headRefOid"], SHA)
        self.assertEqual([c["conclusion"] for c in ask("read_checks", number=8)["result"]["checks"]], ["SUCCESS"])
        self.assertEqual(ask("read_changed_files", number=8)["result"], [{"path": "a.py", "additions": 3, "deletions": 1}])
        comments = ask("read_comments", number=7)["result"]
        self.assertEqual((comments["total"], comments["comments"][0]["body"]), (1, "First"))
        self.assertEqual(ask("read_review_comments", number=8)["result"]["comments"][0]["path"], "a.py")

    def test_what_github_does_not_know_is_a_plain_sentence(self):
        self.assertIn("GitHub has no such", self.host.ask("read_issue", number=404)["error"])

    def test_only_the_owner_can_open_the_socket(self):
        self.assertEqual(stat.S_IMODE(self.host.sock.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.host.sock.parent.stat().st_mode), 0o700)

    def test_a_request_that_makes_no_sense_gets_an_answer_and_the_service_goes_on(self):
        for request in (b"", b"[]", b"{", b"\xff\xfe", b'{"tool": 1}', b'{"agent": "a", "tool": "read_issue", "args": [7]}'):
            with self.host.connect(request) as s:
                self.assertIn("error", json.loads(s.makefile("rb").readline()), request)
        self.assertIn("result", self.host.ask("read_issue", number=7))


if __name__ == "__main__":
    unittest.main()
