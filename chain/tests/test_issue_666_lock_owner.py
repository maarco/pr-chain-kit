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
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="lock-666-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")
sys.path.insert(0, str(ROOT / "chain"))
from recovery import process_start

loader = importlib.machinery.SourceFileLoader("pr_chain_666", str(ROOT / "bin" / "pr-chain"))
spec = importlib.util.spec_from_loader(loader.name, loader)
pc = importlib.util.module_from_spec(spec)
loader.exec_module(pc)


class LockOwner(unittest.TestCase):
    def setUp(self):
        self.other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.addCleanup(self.other.communicate)  # closes its input, which ends it, and reaps it
        self.lock = pc.LOCKS / "101"
        self.addCleanup(shutil.rmtree, self.lock, True)

    def leave_lock(self, pid, start=None):
        self.lock.mkdir(parents=True)
        (self.lock / "pid").write_text(str(pid))
        if start is not None:
            (self.lock / "start").write_text(start)

    def take(self):
        return pc.with_lock(lambda: "ran", key="101", if_held="held")

    def test_a_reused_number_does_not_hold_the_lock(self):
        self.leave_lock(self.other.pid, "the start marker of the killed run")
        self.assertEqual(self.take(), "ran")

    def test_the_same_number_in_a_new_container_does_not_hold_the_lock(self):
        self.leave_lock(os.getpid(), "the start marker of the killed run")
        self.assertEqual(self.take(), "ran")

    def test_a_live_owner_holds_the_lock(self):
        self.leave_lock(self.other.pid, process_start(self.other.pid))
        self.assertEqual(self.take(), "held")

    def test_a_lock_from_an_older_version_holds_while_its_process_lives(self):
        self.leave_lock(self.other.pid)
        self.assertEqual(self.take(), "held")

    def test_the_lock_records_its_owner_and_is_removed(self):
        seen = pc.with_lock(lambda: ((self.lock / "pid").read_text(), (self.lock / "start").read_text()), key="101")
        self.assertEqual(seen, (str(os.getpid()), process_start(os.getpid())))
        self.assertFalse(self.lock.exists())


if __name__ == "__main__":
    unittest.main()
