"""Remote Docker mount paths must not be mistaken for local worker roots."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class RemoteDockerPathCollisionTest(unittest.TestCase):
    def run_cleanup(self, endpoint: str, *, context: str | None = None) -> set[str]:
        from chain.tests.test_issue_659_dead_worker_folders import DeadWorkerFoldersTest

        case = DeadWorkerFoldersTest()
        case.setUp()
        try:
            case.install_fake_docker({})
            worker = case.worker()
            case.addCleanup(worker.close)
            case.write_fake_docker_state({"containers": {
                "remote-other-workspace": {
                    "mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]
                }
            }, "context_host": endpoint})

            changes = {"DOCKER_HOST": endpoint}
            if context is not None:
                changes["DOCKER_CONTEXT"] = context
            with patch.dict(os.environ, changes):
                if context is not None:
                    os.environ.pop("DOCKER_HOST", None)
                worker.close()

            return set(case.fake_docker_state()["containers"])
        finally:
            case.doCleanups()

    def test_remote_docker_host_path_collision_is_left_untouched(self):
        self.assertEqual(self.run_cleanup("ssh://remote.invalid"), {"remote-other-workspace"})

    def test_remote_selected_context_path_collision_is_left_untouched(self):
        self.assertEqual(
            self.run_cleanup("ssh://remote.invalid", context="remote"),
            {"remote-other-workspace"},
        )

    def test_remote_default_context_path_collision_is_left_untouched(self):
        from chain.tests.test_issue_659_dead_worker_folders import DeadWorkerFoldersTest

        case = DeadWorkerFoldersTest()
        case.setUp()
        try:
            case.install_fake_docker({})
            worker = case.worker()
            case.addCleanup(worker.close)
            case.write_fake_docker_state({"containers": {
                "remote-other-workspace": {
                    "mounts": [{"Type": "bind", "Source": str(worker.root / "workspace")}]
                }
            }, "context_host": "ssh://remote.invalid"})
            with patch.dict(os.environ, {}):
                os.environ.pop("DOCKER_HOST", None)
                os.environ.pop("DOCKER_CONTEXT", None)
                worker.close()
            self.assertEqual(set(case.fake_docker_state()["containers"]), {"remote-other-workspace"})
        finally:
            case.doCleanups()


if __name__ == "__main__":
    raise SystemExit(unittest.main())
