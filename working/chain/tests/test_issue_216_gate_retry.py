"""Retrying a human gate and a rate-limited resume with stubbed GitHub."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
loader = importlib.machinery.SourceFileLoader("issue216_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)  # its gh_json stubs answer the GitHub client too (#353)


class GateRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.work_patch = patch.object(pc, "WORK", self.work)
        self.work_patch.start()
        self.addCleanup(self.work_patch.stop)
        self.state = pc.state_path(1)
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.original = {"status": "AWAIT-HUMAN", "head": "h0", "gate_head": "h0", "gate_comment": 123, "gate_at": "time"}
        self.state.write_text(json.dumps(self.original))
        self.verdict = self.work / "ui" / "verdict"
        self.verdict.parent.mkdir()
        self.verdict.write_text("PASS\n")
        (self.verdict.parent / "shots").mkdir()
        (self.verdict.parent / "shots" / "screen.png").write_bytes(
            (ROOT / "docs/images/issue-73-spend-budget.png").read_bytes()
        )

    def test_agent_markers_are_not_feedback(self):
        note = {"user": {"login": "trusted"}, "created_at": "z", "body": "Note é\n<!-- agent-note -->"}
        for endpoint in ("issues/1/comments", "pulls/1/reviews", "pulls/1/comments"):
            with self.subTest(endpoint=endpoint):
                item = dict(note, submitted_at="z", state="COMMENTED", path="a.py", line=1)
                with patch.object(pc, "TRUSTED", {"trusted"}), \
                        patch.object(pc, "gh_json", return_value={"labels": []}), \
                        patch.object(pc, "gh_events", side_effect=lambda url, item=item, endpoint=endpoint: [item] if url.endswith(endpoint) else []):
                    self.assertEqual(pc.human_signal(1, {"gate_at": "a"}), (None, None))

    def test_same_head_keeps_gate_comment(self):
        with patch.object(pc, "DRY", False), patch.object(pc, "gh_json", return_value={"labels": []}), \
                patch.object(pc, "sh", return_value=types.SimpleNamespace(returncode=0, stdout="https://example.invalid/#issuecomment-456", stderr="")), \
                patch.object(pc, "push_shots", return_value=("commit", "shots")) as push, patch.object(pc, "die", return_value="AWAIT-HUMAN") as die:
            self.assertEqual(pc.human_gate(1, "h0", self.verdict, None), "AWAIT-HUMAN")
            push.assert_not_called()
            self.assertIn("123", die.call_args.args[2])
            self.assertEqual(json.loads(self.state.read_text()), self.original)

    def test_new_gate_for_missing_comment_or_changed_head(self):
        for head, response in (("h0", (1, "HTTP 404: Not Found")), ("h1", (0, ""))):
            with self.subTest(head=head), patch.object(pc, "DRY", False), \
                    patch.object(pc, "gh_json", return_value={"labels": []}), \
                    patch.object(pc, "sh") as sh, patch.object(pc, "push_shots", return_value=("c", "s")) as push, \
                    patch.object(pc, "set_state") as state, patch.object(pc, "die", return_value="AWAIT-HUMAN"):
                def shell(*args, response=response, **kwargs):
                    if args[:2] == ("gh", "api") and "123" in args[2]:
                        return types.SimpleNamespace(returncode=response[0], stdout="", stderr=response[1])
                    return types.SimpleNamespace(returncode=0, stdout="https://example.invalid/#issuecomment-456", stderr="")
                sh.side_effect = shell
                pc.human_gate(1, head, self.verdict, None)
                push.assert_called_once()
                self.assertEqual(state.call_args.kwargs["gate_comment"], 456)

    def test_comment_read_failure_is_visible(self):
        with patch.object(pc, "DRY", False), patch.object(pc, "gh_json", return_value={"labels": []}), \
                patch.object(pc, "sh", return_value=types.SimpleNamespace(returncode=1, stdout="", stderr="HTTP 503")), \
                patch.object(pc, "push_shots") as push:
            with self.assertRaises(RuntimeError):
                pc.human_gate(1, "h0", self.verdict, None)
            push.assert_not_called()

    def test_resume_other_error_remains_error(self):
        with patch.object(pc, "pr_info", side_effect=RuntimeError("gh: permission denied")), \
                patch.object(pc, "STOPFILE", self.work / "stop"), patch.object(pc, "log"), \
                patch.object(pc, "chain_label"), patch.object(pc, "ledger"), patch.object(pc, "release"), \
                patch.object(pc, "cleanup_pr"):
            pc.resume_all(None)
            self.assertEqual(json.loads(self.state.read_text())["status"], "ERROR")

    def test_resume_rate_limit_preserves_state_and_retries(self):
        with patch.object(pc, "pr_info", side_effect=[RuntimeError("gh api graphql: API rate limit exceeded"),
                                                       {"state": "OPEN", "author": {"login": "owner"}}]), \
                patch.object(pc, "OUR_AUTHORS", {"owner"}), patch.object(pc, "branch_head", return_value="h0"), \
                patch.object(pc, "human_signal", return_value=(None, None)) as signal, \
                patch.object(pc, "STOPFILE", self.work / "stop"), patch.object(pc, "log"):
            pc.resume_all(None)
            self.assertEqual(json.loads(self.state.read_text()), self.original)
            pc.resume_all(None)
            signal.assert_called_once()


if __name__ == "__main__":
    unittest.main()
