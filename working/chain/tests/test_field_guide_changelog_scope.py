"""The field guide judges changelog edits by the PR's net diff."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

guide = Path(__file__).resolve().parents[1] / "prompts/field-guide.md"
text = " ".join(guide.read_text().split())

assert "`git diff base...head`" in text, "the changelog rule must use the PR net diff"
assert "an edit that a later commit in the branch undoes is not a finding" in text, \
    "an undone branch edit must not be reported"
assert "attribution rule stays per commit" in text, \
    "commit-message attribution must remain a per-commit check"

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = tempfile.mkdtemp(prefix="field-guide-render-")
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)
rendered = pc.render("field-guide.md", SCRATCH_HOME="/scratch", PY="python3", WT="/worktree",
                     DIR="/notes", CALLS_RULE="No limit.")
assert "{{RUFF_GATE}}" not in rendered and "chain/ruff_gate.py" in rendered
print("test_field_guide_changelog_scope: PASS")
