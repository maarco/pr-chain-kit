"""#924: a shared resume pass clears stage and approval labels on resolved PRs."""

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue924_resume", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

PR = 3542
REPO = pc.REPO
STAGE_LABEL = "pr-chain/human-gate"


class ResolvedResumeLabels(unittest.TestCase):
    def resume(self, state):
        root = Path(tempfile.mkdtemp(prefix="issue924-resume-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        saved = root / "prs" / str(PR) / "STATE.json"
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({"status": "AWAIT-HUMAN", "chain_label": STAGE_LABEL, "head": "a" * 40}))
        writes = []

        def github_run(args, **_kwargs):
            writes.append(list(args))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        patches = [
            patch.object(pc, "WORK", root),
            patch.object(pc, "LOCKS", root / "locks"),
            patch.object(pc, "STOPFILE", root / "STOP"),
            patch.object(pc, "pr_state_files", return_value=[saved]),
            patch.object(pc, "pr_info", return_value={"state": state, "headRefName": "branch"}),
            patch.object(pc, "gh_client", return_value=types.SimpleNamespace(
                pr=lambda _number, max_age=15: {"state": state}
            )),
            patch.object(pc, "ledger"),
            patch.object(pc, "cleanup_pr"),
            patch.object(pc, "log"),
            patch.object(pc.place_log, "closed"),
            patch.object(pc, "_shared_owner_context", return_value=None),
            patch.object(pc, "SHARED_BATCH_PUBLISHER", None),
            patch.object(pc.github, "guard_for", return_value=types.SimpleNamespace(check=lambda *_args: None)),
            patch.object(pc.github, "run", side_effect=github_run),
            patch.object(pc.chain_engine.shared_steps, "init"),
            patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
            patch.object(pc.CFG, "land_mode", "pr"),
        ]
        for item in patches:
            item.start()
        try:
            result = pc.shared_resume_all(types.SimpleNamespace(), workers=1)
        finally:
            for item in reversed(patches):
                item.stop()
        return result, writes, json.loads(saved.read_text())

    def test_resume_removes_stage_and_human_approval_labels_without_a_claim(self):
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                result, writes, saved = self.resume(state)
                removals = [
                    args[args.index("--remove-label") + 1]
                    for args in writes
                    if "--remove-label" in args
                ]
                self.assertEqual(result, [(PR, state)])
                self.assertEqual(removals, [STAGE_LABEL, pc.HUMAN_LABEL])
                self.assertEqual(saved["chain_label"], "")

    def test_unclaimed_cleanup_refuses_open_pr_and_unrelated_labels(self):
        with tempfile.TemporaryDirectory(prefix="issue924-policy-") as folder:
            writes = []

            def github_run(args, **_kwargs):
                writes.append(list(args))
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")

            with (
                patch.object(pc, "STOPFILE", Path(folder) / "STOP"),
                patch.object(pc, "_shared_owner_context", return_value=None),
                patch.object(pc, "SHARED_BATCH_PUBLISHER", None),
                patch.object(pc, "gh_client", return_value=types.SimpleNamespace(
                    pr=lambda _number, max_age=15: {"state": "OPEN"}
                )),
                patch.object(pc.github, "guard_for", return_value=types.SimpleNamespace(check=lambda *_args: None)),
                patch.object(pc.github, "run", side_effect=github_run),
            ):
                for label in (STAGE_LABEL, "unrelated"):
                    result = pc._shared_publish_gh([
                        "gh", "pr", "edit", str(PR), "-R", REPO, "--remove-label", label
                    ])
                    self.assertEqual(result.returncode, 75)
                self.assertEqual(writes, [])


if __name__ == "__main__":
    unittest.main()
