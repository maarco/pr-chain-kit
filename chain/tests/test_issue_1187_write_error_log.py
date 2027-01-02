"""A failed GitHub write leaves one log line saying how it failed (#1187)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_publisher import PendingEffect, Publisher
from test_issue_1166_unsent_approval import UnsentLandingWriteTests as Rig


class WriteErrorLogTests(Rig):
    def test_failed_approval_logs_exit_code_and_status_without_the_body(self):
        self.status = "gh: Bad Gateway (HTTP 502) private-body"
        with self.assertLogs("shared_publisher", "WARNING") as logs:
            self.land(Publisher(self.hosts[0], self.claim()), "approve")
        line = "\n".join(logs.output)
        self.assertIn("exit 1", line)
        self.assertIn("HTTP 502", line)
        self.assertNotIn("private-body", line)

    def test_other_errors_log_the_type_only(self):
        def send():
            raise RuntimeError("private-argv")
        with self.assertLogs("shared_publisher", "WARNING") as logs, self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], self.claim()).perform("op", "github-land", {"action": "approve"}, send,
                                                          lambda d: None)
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("private-argv", logs.output[0])

    def test_non_landing_pending_effect_logs_the_type_only(self):
        def send():
            raise PendingEffect("private-body")
        with self.assertLogs("shared_publisher", "WARNING") as logs, self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], self.claim()).perform("op", "github-command", {}, send, lambda d: None)
        self.assertIn("PendingEffect", logs.output[0])
        self.assertNotIn("private-body", logs.output[0])

    def github(self, args, **kwargs):
        result = super().github(args, **kwargs)
        if result.returncode:
            result.stderr = self.status
        return result


for name in [n for n in dir(Rig) if n.startswith("test_")]:
    setattr(WriteErrorLogTests, name, None)  # the base file's own tests run there
del Rig

if __name__ == "__main__":
    unittest.main()
