"""The chain's own status comments after a human gate are not a person's feedback (#484)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue484_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)

STATUS = ("shared run ended with AWAIT-HUMAN: UI PR passed, screenshots posted\n\n"
          "Environment `env` · run `run` · checkpoint `abc`\n\n<!-- pr-chain-event:" + "0" * 64 + " -->")
ENDPOINTS = ("issues/1/comments", "pulls/1/reviews", "pulls/1/comments")


class StatusComments(unittest.TestCase):
    def signal(self, body, endpoint):
        item = {"user": {"login": "trusted"}, "created_at": "z", "submitted_at": "z", "state": "COMMENTED",
                "path": "a.py", "line": 1, "body": body}
        with patch.object(pc, "TRUSTED", {"trusted"}), patch.object(pc, "gh_json", return_value={"labels": []}), \
                patch.object(pc, "gh_events", side_effect=lambda url: [item] if url.endswith(endpoint) else []):
            return pc.human_signal(1, {"gate_at": "a"})

    def test_a_status_comment_of_the_shared_workflow_is_no_feedback(self):
        for endpoint in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.signal(STATUS, endpoint), (None, None))

    def test_a_status_comment_with_several_events_is_no_feedback_but_a_person_s_words_in_it_are(self):
        """#731: a run edits one comment, so it holds one event after another."""
        later = ("starting review at abc123\n\nEnvironment `env` · run `run` · 2026-12-23 12:34 UTC\n\n<!-- pr-chain-event:"
                 + "1" * 64 + " -->")
        for endpoint in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.signal(f"{later}\n\n{STATUS}", endpoint), (None, None))
                for body in (f"{later}\n\nPlease move the button.\n\n{STATUS}", f"{later}\n\n{STATUS}\n\nPlease move the button."):
                    self.assertEqual(self.signal(body, endpoint)[0], "feedback", body)

    def test_a_person_s_comment_is_still_feedback(self):
        for endpoint in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                kind, notes = self.signal("Please move the button to the left.", endpoint)
                self.assertEqual(kind, "feedback")
                self.assertEqual(len(notes), 1)

    def test_a_person_s_comment_that_contains_an_event_marker_is_still_feedback(self):
        body = "Please investigate this status:\n\n<!-- pr-chain-event:" + "0" * 64 + " -->"
        for endpoint in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                kind, notes = self.signal(body, endpoint)
                self.assertEqual(kind, "feedback")
                self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main()
