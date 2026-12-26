"""Configured guide text stays literal when it contains placeholder-shaped words (issue 761)."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def test_configured_guide_text_stays_literal():
    with tempfile.TemporaryDirectory(prefix="render-guide-") as tmp:
        os.environ["KIT_WORK"] = tmp
        loader = importlib.machinery.SourceFileLoader("prchain_guide", str(root / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)

        prompt = Path(tmp) / "prompt.md"
        guide_template = Path(tmp) / "guide.md"
        configured_guide = Path(tmp) / "configured-guide.md"
        prompt.write_text("{{GUIDE}}")
        guide_template.write_text("Base branch {{BASE_BRANCH}}.")
        configured_guide.write_text("Literal token {{SOME_WORD}}.")
        pc.config.prompt_file = lambda name: guide_template if name == "field-guide.md" else prompt
        pc.CFG.field_guide = configured_guide

        assert pc.render("prompt.md", BASE_BRANCH="main") == (
            "Base branch main.\n\nLiteral token {{SOME_WORD}}."
        )


test_configured_guide_text_stays_literal()
print("configured guide literal text: PASS")
