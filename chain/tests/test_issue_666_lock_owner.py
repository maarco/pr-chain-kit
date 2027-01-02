"""#666: a lock left by a killed run must not block the PR when another program now has its process number."""
import fixture_config  # noqa: I001
import atexit
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="lock-666-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")

loader = importlib.machinery.SourceFileLoader("pr_chain_666", str(ROOT / "bin" / "pr-chain"))
spec = importlib.util.spec_from_loader(loader.name, loader)
pc = importlib.util.module_from_spec(spec)
loader.exec_module(pc)


HOLDER = """
import fcntl, os, sys
os.makedirs(sys.argv[1])
open(sys.argv[1] + "/flock", "w").close()
open(sys.argv[1] + "/pid", "w").write("1")  # its number in its own container; here another process has it
folder = os.open(sys.argv[1], os.O_RDONLY)
fcntl.flock(folder, fcntl.LOCK_EX)
print("holding", flush=True)
sys.stdin.read()
"""


class LockOwner(unittest.TestCase):
    def setUp(self):
        self.lock = pc.LOCKS / "101"
        self.addCleanup(shutil.rmtree, self.lock, True)

    def leave_lock(self, pid, *files):
        self.lock.mkdir(parents=True)
        (self.lock / "pid").write_text(str(pid))
        for name in files:
            (self.lock / name).touch()

    def take(self):
        return pc.with_lock(lambda: "ran", key="101", if_held="held")

    def test_a_live_owner_holds_the_lock_until_it_is_killed(self):
        owner = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(owner.communicate)
        self.addCleanup(owner.kill)
        self.assertEqual(owner.stdout.readline(), b"holding\n")
        self.assertEqual(self.take(), "held", "its process number means nothing here, and it still runs")
        owner.kill()
        owner.wait()
        self.assertEqual(self.take(), "ran")

    def test_a_reused_number_does_not_hold_the_lock_of_a_killed_run(self):
        self.leave_lock(os.getppid(), "flock")  # a live process that never took the lock
        self.assertEqual(self.take(), "ran")

    def test_the_same_number_in_a_new_container_does_not_hold_the_lock(self):
        self.leave_lock(os.getpid(), "flock")
        self.assertEqual(self.take(), "ran")

    def test_a_lock_from_an_older_version_holds_while_its_process_lives(self):
        self.leave_lock(os.getppid())
        self.assertEqual(self.take(), "held")
        (self.lock / "pid").write_text("0")
        self.assertEqual(self.take(), "ran")

    def test_a_lock_that_is_being_taken_is_not_free(self):
        """Another chain arrives after the lock folder exists and before its owner is written into it."""
        seen, own_pid = [], os.getpid()
        other = threading.Thread(target=lambda: seen.append(self.take()))

        def slow_pid():
            if not other.ident:
                other.start()
                other.join(0.5)
            return own_pid

        with patch.object(pc.os, "getpid", slow_pid):
            first = pc.with_lock(lambda: other.join(120) or "ran", key="101")
        self.assertEqual((first, seen), ("ran", ["held"]))

    def test_a_finished_command_leaves_nothing_behind(self):
        self.assertEqual(pc.with_lock(lambda: (self.lock / "pid").read_text(), key="101"), str(os.getpid()))
        self.assertEqual(list(pc.LOCKS.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
