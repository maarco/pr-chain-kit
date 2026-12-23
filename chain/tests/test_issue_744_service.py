"""#744: starting, watching and stopping the gateway service. When it is down, only agents notice: the kit's own calls go on."""
import json
import os
import signal
import stat
import subprocess
import sys
import time
import unittest

from fake_github_rest import REPO, ROOT, FakeGitHub, Host


class ServiceLife(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.host = Host(self.github)
        self.addCleanup(self.host.close)

    def started(self):
        p = self.host.gateway("start")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def pid(self):
        return int((self.host.sock.parent / "pid").read_text())

    def test_start_status_and_stop(self):
        down = self.host.gateway("status")
        self.assertEqual(down.returncode, 1)
        self.assertIn("pr-chain gateway start", down.stdout)
        self.assertFalse(self.host.sock.parent.exists(), "looking must leave nothing behind")
        self.assertIn("the gateway runs", self.started())
        first = self.pid()
        self.assertIn("already running", self.started())
        self.assertEqual(self.pid(), first)
        up = self.host.gateway("status")
        self.assertEqual(up.returncode, 0)
        for text in (f"pid {first}", REPO, "status/blocked", str(self.host.sock), "pr-chain gateway install"):  # not installed yet
            self.assertIn(text, up.stdout)
        self.assertEqual(stat.S_IMODE((self.host.sock.parent / "log").stat().st_mode), 0o600)
        self.assertEqual(self.host.gateway("stop").returncode, 0)
        self.assertFalse(self.host.sock.exists())
        self.assertEqual(self.host.gateway("status").returncode, 1)
        self.assertEqual(self.host.gateway("stop").returncode, 0)

    def test_a_service_that_was_killed_is_noticed_and_starts_again(self):
        self.started()
        os.kill(self.pid(), signal.SIGKILL)
        end = time.monotonic() + 10
        while self.host.gateway("status").returncode == 0 and time.monotonic() < end:
            time.sleep(0.05)
        self.assertIn("not running", self.host.gateway("status").stdout)
        self.assertTrue(self.host.sock.exists(), "the socket it left behind is part of this test")
        self.started()
        self.assertIn("result", self.host.ask("read_issue", number=7))

    def test_a_call_that_is_out_when_the_service_stops_still_gets_its_answer(self):
        self.started()
        self.github.work = 1.0
        with self.host.connect({"agent": "a", "tool": "add_comment", "args": {"number": 7, "body": "x"}}) as s:
            end = time.monotonic() + 30
            while not self.github.calls and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(self.github.calls, "the call never reached GitHub")
            self.assertEqual(self.host.gateway("stop").returncode, 0)
            self.assertIn("result", json.loads(s.makefile("rb").readline()))

    def test_a_read_nobody_waits_for_any_more_is_not_sent(self):
        self.started()
        self.github.work = 2.0  # longer than it takes 80 agents to come and go, also on a busy computer
        crowd = [self.host.connect({"agent": "a", "tool": "read_issue", "args": {"number": 100 + i}}) for i in range(80)]
        for s in crowd:
            s.close()
        self.assertEqual(self.host.gateway("stop").returncode, 0)
        self.assertLessEqual(len(self.github.calls), 32, "only what was at work when the agents hung up")

    def test_the_kit_s_own_calls_go_on_without_the_service(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import config, github; config.configure_standalone(); "
                "print(github.run(['api', sys.argv[2]], check=True).stdout)")
        p = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "chain"), f"repos/{REPO}/issues/7"], env=self.host.env,
                           capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(json.loads(p.stdout or "{}").get("title"), "Title 7", p.stderr)

    def test_what_keeps_it_from_starting_is_said_in_plain_words(self):
        no_token = self.host.gateway("start", GH_TOKEN="")
        self.assertIn("gh auth login", no_token.stderr)
        too_long = self.host.gateway("start", PR_CHAIN_STATE_DIR=str(self.host.home / ("x" * 110)))
        self.assertIn("PR_CHAIN_STATE_DIR", too_long.stderr)
        self.assertNotIn(0, (no_token.returncode, too_long.returncode))

    def test_a_long_log_is_put_aside_at_the_next_start(self):
        self.started()
        self.host.gateway("stop")
        (self.host.sock.parent / "log").write_text("x" * 6_000_000)
        self.started()
        self.assertLess(len(self.host.log()), 10_000)
        self.assertEqual((self.host.sock.parent / "log.old").stat().st_size, 6_000_000)


if __name__ == "__main__":
    unittest.main()
