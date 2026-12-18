"""#499: shared GitHub calls are measured and GraphQL work is serialized per account."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))

import github  # noqa: E402, RUF100


class FakeGitHub:
    def __init__(self, secondary_once=False):
        self.calls = []
        self.secondary_once = secondary_once
        self.active_graphql = 0
        self.max_graphql = 0
        self.lock = threading.Lock()

    def __call__(self, argv, env=None, cwd=None, timeout=300, input=None):
        args = [str(arg) for arg in argv[1:]]
        with self.lock:
            self.calls.append(args)
        if args[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "shared-account\n", "")
        if args[:2] == ["api", "rate_limit"]:
            resources = {name: {"remaining": 4000, "limit": 5000, "reset": 9999999999}
                         for name in ("core", "graphql")}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": resources}), "")
        if args[:1] == ["api"] and "graphql" in args:
            with self.lock:
                self.active_graphql += 1
                self.max_graphql = max(self.max_graphql, self.active_graphql)
                limited = self.secondary_once
                self.secondary_once = False
            try:
                time.sleep(0.03)
            finally:
                with self.lock:
                    self.active_graphql -= 1
            if limited:
                response = ("HTTP/2.0 403 Forbidden\r\nretry-after: 20\r\n"
                            "x-ratelimit-remaining: 4000\r\n\r\n"
                            '{"message":"You have exceeded a secondary rate limit"}')
                return subprocess.CompletedProcess(argv, 1, response, "")
            return subprocess.CompletedProcess(argv, 0, '{"data":{}}', "")
        return subprocess.CompletedProcess(argv, 0, "{}", "")


class Issue499GitHubTrafficTests(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="issue499-state-")
        os.environ["PR_CHAIN_STATE_DIR"] = self.state
        os.environ["GH_TOKEN"] = "ghp_" + "A" * 36
        github._LOGIN_MEMO.clear()
        self.fake = FakeGitHub()
        github.set_spawn(self.fake)

    def test_calls_are_logged_and_the_busy_graphql_minute_is_reported(self):
        base = int(time.time() // 60) * 60
        env_a = {"GH_TOKEN": os.environ["GH_TOKEN"], "PR_CHAIN_GH_CALLER": "loop-a"}
        env_b = {"GH_TOKEN": os.environ["GH_TOKEN"], "PR_CHAIN_GH_CALLER": "loop-b"}
        with patch.object(github.time, "time", return_value=base + 10):
            for _ in range(2):
                github.run(["api", "graphql"], env=env_a)
        with patch.object(github.time, "time", return_value=base + 70):
            for _ in range(3):
                github.run(["api", "graphql"], env=env_b)

        records = github.call_log(now=base + 75)
        self.assertGreaterEqual(len(records), 5)
        self.assertEqual({row["kind"] for row in records}, {"GraphQL", "REST"})
        self.assertTrue(all(row["caller"] and row["duration_ms"] >= 0 for row in records))
        self.assertIn("loop-a", {row["caller_id"] for row in records})
        summary = github.call_summary(now=base + 75)
        account = github.account_key("shared-account")
        busiest = summary[account]["busiest_graphql_minute"]
        self.assertEqual(busiest["start"], base + 60)
        self.assertEqual(busiest["calls"], 3)

    def test_graphql_calls_for_one_account_are_serialized_across_callers(self):
        barrier = threading.Barrier(3)

        def request(caller):
            env = {"GH_TOKEN": os.environ["GH_TOKEN"], "PR_CHAIN_GH_CALLER": caller}
            barrier.wait()
            github.run(["api", "graphql"], env=env)

        threads = [threading.Thread(target=request, args=(f"loop-{n}",)) for n in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()
        self.assertEqual(self.fake.max_graphql, 1)

    def test_secondary_retry_after_blocks_only_its_caller_for_that_interval(self):
        self.fake.secondary_once = True
        token = os.environ["GH_TOKEN"]
        env_a = {"GH_TOKEN": token, "PR_CHAIN_GH_CALLER": "loop-a"}
        env_b = {"GH_TOKEN": token, "PR_CHAIN_GH_CALLER": "loop-b"}
        before = time.time()
        limited = github.run(["api", "-i", "graphql"], env=env_a)
        self.assertEqual(limited.returncode, github.EX_LIMITED)
        blocked = github.run(["api", "-i", "graphql"], env=env_a)
        self.assertEqual(blocked.returncode, github.EX_LIMITED)
        other = github.run(["api", "-i", "graphql"], env=env_b)
        self.assertEqual(other.returncode, 0)
        local = github.guard_for(env_a).state()["graphql"]["blocked_until"]
        self.assertGreaterEqual(local - before, 19)
        self.assertLessEqual(local - before, 21)
        self.assertFalse(github.guard_for(env_b).state()["graphql"].get("blocked_until", 0) > time.time())


if __name__ == "__main__":
    unittest.main()
