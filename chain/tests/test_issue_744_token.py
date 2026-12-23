"""#744: the service holds the token. No answer, no error, no log and no file of the gateway ever does."""
import json
import unittest

from fake_github_rest import TOKEN, FakeGitHub, Host

ODD = "zz9-odd-shaped-credential-4711"  # nothing about it looks like a token, so only its value can give it away


class Token(unittest.TestCase):
    def talk(self, token):
        """Everything an agent and a reader of the log can see, when GitHub and `gh` put the token wherever they can."""
        github = FakeGitHub()
        host = Host(github)
        host.env["GH_TOKEN"] = token
        self.addCleanup(host.close)
        started = host.gateway("start")
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        github.pages["issues/7"]["body"] = f"before {token} after"
        seen = [host.ask("read_issue", number=7)]
        self.assertIn("before [redacted] after", seen[0]["result"]["body"])
        broken = {"rc": 1, "out": "", "err": f"error: Authorization: token {token} was sent to api.github.com\n"}
        for tool, args in (("read_issue", {"number": 8}), ("add_comment", {"number": 8, "body": "x"}), ("list_issues", {})):
            github.answer_next = [broken]
            seen.append(host.ask(tool, **args))
            self.assertIn("error", seen[-1], tool)
        github.answer_next = [{"rc": 0, "out": f"HTTP/2.0 200 X\r\n\r\nnot json {token}", "err": ""}]
        seen.append(host.ask("read_issue", number=8))
        self.assertIn("error", seen[-1])
        seen.append(host.ask(f"read_{token}", number=8))
        shown = [json.dumps(seen), host.log(), host.gateway("status").stdout, host.gateway("stop").stdout]
        files = [path.read_bytes().decode(errors="replace") for path in (host.home / "s").rglob("*") if path.is_file()]
        self.assertGreater(len(files), 3)
        return shown + files, github

    def test_a_github_token_is_in_no_answer_error_log_or_file(self):
        shown, _ = self.talk(TOKEN)
        self.assertEqual([text for text in shown if TOKEN in text], [])

    def test_a_token_of_any_other_shape_neither(self):
        shown, _ = self.talk(ODD)
        self.assertEqual([text for text in shown if ODD in text], [])

    def test_a_secret_an_agent_pastes_is_taken_out_of_its_comment(self):
        github = FakeGitHub()
        host = Host(github)
        self.addCleanup(host.close)
        host.gateway("start")
        self.assertIn("result", host.ask("add_comment", number=7, body="my key is ghp_" + "Q" * 36))
        self.assertTrue(github.comments[7][-1]["body"].endswith("my key is [redacted]"))


if __name__ == "__main__":
    unittest.main()
