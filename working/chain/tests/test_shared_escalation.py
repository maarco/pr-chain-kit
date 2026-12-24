"""Exercise the CLI paths the loop uses with an isolated model command and no external agent."""
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]


class SharedEscalationTests(unittest.TestCase):
    def test_configured_judge_reaches_each_entry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            work = Path(tmp)
            os.environ["KIT_WORK"] = tmp
            os.environ["PR_CHAIN_CONFIG"] = fixture_config.make()
            os.environ.pop("PR_CHAIN_ESCALATE_MODEL", None)
            models = Path(os.environ["PR_CHAIN_CONFIG"]).with_name("models.json")
            config = json.loads(models.read_text())
            config["role_models"]["escalate"] = "cmd:judge"
            config["commands"]["judge"] = "codex exec -m test-judge <brief.md>"
            models.write_text(json.dumps(config))
            loader = importlib.machinery.SourceFileLoader("shared_escalation", str(ROOT / "bin/pr-chain"))
            pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(pc)
            findings = work / "ci.md"
            findings.write_text("FAIL\nFindings:\n- P1 ci:0 - required CI is red\n")
            calls = []

            def agent(role, model, brief, cwd, outdir, pr):
                calls.append((role, model, getattr(model, "name", None), pr))
                (outdir / "decision.md").write_text("ESCALATE\nCheck runner availability.\n")
                return {"rc": 0}

            def run(_globals, number, args, **kwargs):
                pc.judge_dispute(42, findings, "No test started.")
                pc.cap_stop(43)
                return "NEEDS-PERSON"

            shared = pc.chain_engine.shared_steps
            with (
                patch.object(pc, "run_agent", agent),
                patch.dict(pc.LIM, max_agent_runs_per_pr=2, agent_runs_ceiling=4),
                patch.object(pc, "agent_run_count", return_value=2),
                patch.object(pc, "backup_config"),
                patch.object(pc, "batch_step", return_value=[]),
                patch.object(shared, "init"),
                patch.object(shared, "remote_resume_candidates", return_value=[(42, {"status": "WAITING-CI"})]),
                patch.object(pc.chain_engine, "run", side_effect=run),
            ):
                for command in ("auto", "resume", "issue", "scout", "run", "land"):
                    argv = ["pr-chain", command]
                    if command in ("issue", "run", "land"):
                        argv.append("42")
                    with self.subTest(command=command), patch.object(sys, "argv", argv):
                        calls.clear()
                        pc.ESCALATE_MODEL = None
                        pc.main()
                        self.assertEqual(calls, [("escalate", "codex:test-judge", "judge", n) for n in (42, 43)])

                with patch.object(sys, "argv", ["pr-chain", "auto", "--escalate-model", "codex:override"]):
                    calls.clear()
                    pc.main()
                    self.assertEqual(calls, [("escalate", "codex:override", None, n) for n in (42, 43)])


if __name__ == "__main__":
    unittest.main()
