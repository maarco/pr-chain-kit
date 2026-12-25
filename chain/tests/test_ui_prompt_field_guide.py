"""The UI prompt must expand built-ins after the shared guide is inserted."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
with tempfile.TemporaryDirectory(prefix="ui-prompt-") as tmp:
    os.environ["KIT_WORK"] = tmp
    loader = importlib.machinery.SourceFileLoader("prchain_ui_prompt", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    rendered = pc.render("ui-review.md", PR=1, HEAD="head", MAIN="main", WT="/wt", DIR="/out",
                         UI_FILES="index.html", STACK_URL="http://127.0.0.1:8000", SHOTS="/shots",
                         TERM_SHOTS="", TERM_SHOOT="", UI_SHOOT="/shoot", CALLS=50, CALLS_SOFT=40,
                         SCRATCH_HOME="/scratch", PY="python3", SRC="/wt", FIXER_EVIDENCE="")
    assert "{{RUFF_GATE}}" not in rendered
    assert "chain/ruff_gate.py" in rendered
    stack_broken = next(line for line in rendered.splitlines() if line.startswith("| `STACK-BROKEN`"))
    assert "the shooter reports a screenshot still loading after its 60-second wait for every PR kind" in stack_broken
    assert "For Kind B use the proof (2b) instead; other broken-stack cases do not stop it." in stack_broken
print("UI prompt field guide: PASS")
