"""The end of a run reads its claim only after it knows that the heartbeat thread has ended (#883)."""

import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps


class LastWriteDuringTheReadTest(unittest.TestCase):
    def test_a_write_opened_during_the_read_is_not_missed(self):
        claim = SimpleNamespace(generation="g1", run_id="run-a", pending_effect=None)
        read_begins = threading.Event()

        def heartbeat():
            read_begins.wait(60)
            claim.pending_effect = {"kind": "stage-comment"}

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()

        def read(_resource):
            """GitHub answers with the state from the start of the call; the heartbeat ends before the answer is here."""
            answer = SimpleNamespace(record=SimpleNamespace(**vars(claim)))
            read_begins.set()
            thread.join(60)
            return answer

        owner = SimpleNamespace(
            authority=SimpleNamespace(read=read), resource="pr-1", generation="g1", run_id="run-a",
            supervisor=SimpleNamespace(_thread=thread),
        )
        with patch.object(shared_steps, "time") as clock:
            clock.monotonic.return_value = 0.0
            clock.sleep.side_effect = lambda _seconds: setattr(claim, "pending_effect", None)  # GitHub's answer arrives
            self.assertTrue(shared_steps._own_write_is_finished(SimpleNamespace(), owner, 60))
        self.assertIsNone(claim.pending_effect, "the run went on while its own write was still open")


if __name__ == "__main__":
    unittest.main()
