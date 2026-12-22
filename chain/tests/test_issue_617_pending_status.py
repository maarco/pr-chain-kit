"""Issue #617: status must name a PR whose GitHub post is unconfirmed."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
sys.dont_write_bytecode = True


def _load_pr_chain():
    loader = importlib.machinery.SourceFileLoader("prchain_issue_617", str(ROOT / "bin/pr-chain"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class PendingTimelineStatusTests(unittest.TestCase):
    def test_status_names_pr_waiting_on_unconfirmed_github_post(self):
        with tempfile.TemporaryDirectory() as temp:
            os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
            os.environ["KIT_WORK"] = str(Path(temp) / "work")
            os.environ["PR_CHAIN_WT_ROOT"] = str(Path(temp) / "wt")
            pc = _load_pr_chain()
            pc.WORK = Path(temp) / "work"
            state_path = pc.WORK / "prs" / "536" / "STATE.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps({"status": "RECOVERY-RETRY", "head": "abc12345"}))
            pending = {
                "kind": "github-timeline",
                "operation_id": "audit-comment",
                "started_at_utc_ms": 1_800_000_000_000,
                "details": {"repository": "sample/example", "action": "comment", "number": 536,
                            "marker": "<!-- publication -->", "login": "controller", "body": "audit"},
            }
            authority = SimpleNamespace(
                read=lambda _resource: SimpleNamespace(record=SimpleNamespace(pending_effect=pending))
            )
            pc.config.SHARED_CONFIG = {}
            pc._shared_batch_authority = lambda: authority
            pc.github_lines = list
            pc.loop_slot_lines = list
            pc.stranded_checkpoint_lines = list
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                pc.cmd_status(None)

        self.assertIn("# 536", output.getvalue())
        self.assertIn("waiting on an unconfirmed GitHub post", output.getvalue())


if __name__ == "__main__":
    unittest.main()
