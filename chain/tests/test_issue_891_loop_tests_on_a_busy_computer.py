"""A slow child must not give the shared loop another turn before it stops."""

import unittest

import test_shared_loop_policy


class SlowChildTests(unittest.TestCase):
    def test_slow_auto_starts_only_once(self):
        policy = test_shared_loop_policy.SharedLoopPolicyTests()
        calls = policy._run_loop(2, shared=True, stop_command="auto", stop_delay=9)
        self.assertEqual([args[0] for args in calls].count("auto"), 1, calls)


if __name__ == "__main__":
    unittest.main()
