"""The redesign prompt does not invent a root fragment path without a configured folder."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("prchain_issue_801_redesign", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

values = {
    "PR": 801,
    "HEAD": "abc123",
    "VERDICT": "- P2 prompt uses a root fragment path",
    "CI_EVIDENCE": "",
    "MERGE_STATE": "clean",
    "WT": "/worktree",
    "DIR": "/notes",
    "BRANCH": "topic",
    "SCRATCH_HOME": "/scratch",
    "PY": "python3",
    "SRC": "/src",
    "FE": "/frontend",
    "CALLS": 80,
}
pc.CFG.fragment_dir = ""
empty_folder_prompt = pc.render("redesign.md", **values)
pc.CFG.fragment_dir = "release-notes"
configured_folder_prompt = pc.render("redesign.md", **values)

assert "User-visible changes add `/<issue>.<section>.md`" not in empty_folder_prompt
assert "No PR note folder is configured, so do not add a fragment file." in empty_folder_prompt
assert "User-visible changes add `release-notes/<issue>.<section>.md`" in configured_folder_prompt
print("empty fragment redesign prompt: PASS")
