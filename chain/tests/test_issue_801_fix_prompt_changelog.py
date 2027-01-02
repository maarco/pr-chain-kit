"""Rendered fixer briefs scope changelog protection to configured files and allow their own note."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("prchain_issue_801", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_801", loader))
loader.exec_module(pc)
pc.CFG.changelog_forbidden = ("CHANGELOG.md", "release/ARCHIVE.md")
pc.CFG.fragment_dir = "release-notes"

brief_values = {
    "PR": 801,
    "ROUND": 1,
    "HEAD": "abc123",
    "VERDICT": "- P2 release-notes/801.fixed.md has a wrong sentence",
    "VERDICT_DIR": "none",
    "MERGE_STATE": "clean",
    "WT": "/worktree",
    "DIR": "/notes",
    "BRANCH": "topic",
    "SCRATCH_HOME": "/scratch",
    "SRC": "/src",
    "PY": "python3",
    "RUFF_GATE": "/ruff-gate.py",
    "CI_EVIDENCE": "",
    "CALLS": 80,
    "CALLS_SOFT": 70,
}
brief = pc.render("fix.md", **brief_values)
pc.CFG.fragment_dir = ""
empty_fragment_brief = pc.render("fix.md", **brief_values)
pc.CFG.fragment_dir = "release-notes"

checks = {
    "rendered brief lists each configured forbidden changelog file": (
        "CHANGELOG.md" in brief and "release/ARCHIVE.md" in brief
    ),
    "rendered brief permits and requires correcting the PR's named note": (
        "The pull request's own note under `release-notes/` is outside that restriction: "
        "you may and must correct it when a finding names it." in brief
    ),
    "empty fragment folder does not render a root-note exception": (
        "No pull-request note folder is configured, so no note exception applies." in empty_fragment_brief
        and "own `/` note" not in empty_fragment_brief
        and "under `/`" not in empty_fragment_brief
    ),
}
for name, passed in checks.items():
    print(("ok   " if passed else "FAIL ") + name)

if not all(checks.values()):
    raise SystemExit(1)
print("issue 801 fixer changelog brief: ok")
