"""#656: an agent's exit is the normal end of a stage. It must not end the run's shared ownership."""
import os
import pathlib
import subprocess
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import procs
import shared_steps as shared


class AgentExitKeepsOwnership(unittest.TestCase):
    def setUp(self):
        snapshot = SimpleNamespace(record=SimpleNamespace(heartbeat_sequence=1))
        self.owner = SimpleNamespace(kind="pr", number=7, resource="pr-7", generation="gen-1", run_id="run-1", snapshot=snapshot,
                                     supervisor=None, active_worker=(None, None),
                                     authority=SimpleNamespace(heartbeat=lambda *_a, **_kw: snapshot))
        self.ctx = SimpleNamespace(node="review", shared=SimpleNamespace(workflow={}, owner=self.owner),
                                   pc=SimpleNamespace(DRY=False, log=lambda *_a: None, pid_alive=procs.pid_alive,
                                                      SHARED_ACTIVE_LOCK=threading.RLock()))
        for name in ("_publisher", "_register_environment", "_visibility"):
            patch = mock.patch.object(shared, name)
            patch.start()
            self.addCleanup(patch.stop)
        shared._start_supervisor(self.ctx, self.owner)
        self.addCleanup(self.owner.supervisor.release)

    def test_an_agent_that_exited_but_is_not_collected_yet(self):
        child = subprocess.Popen([sys.executable, "-c", ""])
        self.addCleanup(child.wait)
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)  # exited, still uncollected
        self.owner.active_worker = (None, child.pid)
        self.owner.supervisor.tick()
        self.owner.supervisor.assert_owned()

    def test_an_agent_that_was_collected_before_its_pid_is_cleared(self):
        child = subprocess.Popen([sys.executable, "-c", ""])
        child.wait()
        self.owner.active_worker = (None, child.pid)
        self.owner.supervisor.tick()
        self.owner.supervisor.assert_owned()

    def test_a_stopped_owner_still_loses_ownership(self):
        self.owner.stopped = True
        self.owner.supervisor.tick()
        with self.assertRaises(Exception) as caught:
            self.owner.supervisor.assert_owned()
        self.assertEqual(type(caught.exception).__name__, "OwnershipLost")


if __name__ == "__main__":
    unittest.main()
