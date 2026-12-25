"""A test that starts a fold of its own never waits for the check slot of the fold that runs it."""
import fcntl
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import fixture_config  # noqa: F401  (each test process gets private folders)

TESTS = pathlib.Path(__file__).resolve().parent
FOLD = "agent-kit/land/fold.py"


class OwnCheckSlot(unittest.TestCase):
    def test_a_test_of_the_fold_ends_while_the_outer_fold_holds_the_slot(self):
        with tempfile.TemporaryDirectory(prefix="pr-chain-outer-slot-") as slots, \
                open(pathlib.Path(slots) / "slot-1.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # what a running fold does while it runs a test
            env = {**os.environ, "PR_CHAIN_CHECK_SLOTS": "1", "PR_CHAIN_CHECK_SLOT_DIR": slots}
            inner = subprocess.Popen([sys.executable, "-B", str(TESTS / "test_issue_253_fold_flake.py")], env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            try:
                out, _ = inner.communicate(timeout=90)
            except subprocess.TimeoutExpired:
                os.killpg(inner.pid, 9)  # the fold it started is asleep and would outlive it
                self.fail("the test still waits for the slot of the fold that runs it: " + inner.communicate()[0][-400:])
            self.assertEqual(inner.returncode, 0, out[-1200:])

    def test_every_test_that_starts_a_fold_loads_the_fixture(self):
        missing = [p.name for p in sorted(TESTS.glob("test_*.py"))
                   if FOLD in (text := p.read_text(encoding="utf-8")) and "fixture_config" not in text]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
