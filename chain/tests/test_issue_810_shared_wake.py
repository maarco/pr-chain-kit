"""A pull request parked MODEL-LIMIT under a shared claim comes back by itself when the pause ends (#810).

While the model command is paused the claim stays parked at the same head. The end of the pause, a new head or a
start by number each wake it. No person and no label is involved."""
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
retry = importlib.import_module("test_issue_547_shared_retries")

PAUSED_UNTIL = 1_900_000_000


class ModelLimitWake(unittest.TestCase):
    def setUp(self):
        retry.SharedRetryCapTest.setUp(self)
        self.paused = {"solo": PAUSED_UNTIL}
        self.pc.model_limit_until = lambda name: self.paused.get(name, 0)

    def _wake(self, *, requested=False):
        saved = {"status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo"}
        return retry.SharedRetryCapTest._wake(self, "status:MODEL-LIMIT", saved, requested=requested)

    def test_stays_parked_while_the_command_is_paused(self):
        self.assertEqual(self._wake(), (False, False))

    def test_shared_checkpoint_keeps_model_name_while_paused(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(retry.json.dumps({
            "status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo",
        }), encoding="utf-8")
        self.ctx.shared.owner = SimpleNamespace(kind="pr")
        saved = retry.shared_steps._safe_saved_state(self.ctx)
        snapshot = retry.make_parked_snapshot("status:MODEL-LIMIT")
        selected = {"kind": "pr", "number": retry.PR, "requested": False}
        self.assertFalse(retry.shared_steps._machine_park_wakes(self.ctx, selected, snapshot, saved))

    def test_wakes_by_itself_when_the_pause_ends(self):
        self.paused.clear()
        self.assertEqual(self._wake(), (True, True))

    def test_a_start_by_number_wakes_it_during_the_pause(self):
        self.assertEqual(self._wake(requested=True), (True, True))

    def test_a_new_head_wakes_it_during_the_pause(self):
        self.info["headRefOid"] = retry.NEW_HEAD
        self.assertEqual(self._wake(), (True, True))


if __name__ == "__main__":
    unittest.main()
