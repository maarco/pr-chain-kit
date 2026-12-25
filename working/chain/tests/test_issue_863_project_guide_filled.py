"""The project field guide is a template: known placeholders are filled, unknown words in double braces stay (issue 863)."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def test_known_placeholders_of_the_project_guide_are_filled():
    with tempfile.TemporaryDirectory(prefix="render-guide-863-") as tmp:
        os.environ["KIT_WORK"] = tmp
        loader = importlib.machinery.SourceFileLoader("prchain_guide_863", str(root / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)

        files = {name: Path(tmp) / name for name in ("prompt.md", "field-guide.md", "project.md")}
        files["prompt.md"].write_text("{{GUIDE}}\nVerdict: {{VERDICT}}")
        files["field-guide.md"].write_text("Work in {{WT}}.")
        files["project.md"].write_text("Run `PYTHONPATH={{SRC}} {{PY}} -m pytest` in {{WT}}, base {{BASE_BRANCH}}. Literal {{SOME_WORD}}.")
        pc.config.prompt_file = files.__getitem__
        pc.CFG.field_guide = files["project.md"]

        said = pc.render("prompt.md", WT="/work", SRC="/work/src", PY="python3", VERDICT="the text {{PY}} stays")
        assert "Run `PYTHONPATH=/work/src python3 -m pytest` in /work, base main. Literal {{SOME_WORD}}." in said, said
        assert said.endswith("Verdict: the text {{PY}} stays"), "text that comes in with a value is never filled (#761)"


test_known_placeholders_of_the_project_guide_are_filled()
print("project guide placeholders: PASS")
