"""Text that comes into a prompt with a value is not searched for placeholders (issue 761)."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
with tempfile.TemporaryDirectory(prefix="render-") as tmp:
    os.environ["KIT_WORK"] = tmp
    loader = importlib.machinery.SourceFileLoader("prchain_render", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    prompt = Path(tmp) / "prompt.md"
    pc.config.prompt_file = lambda name: prompt


def test_words_in_a_value_stay_as_they_are():
    prompt.parent.mkdir(exist_ok=True)
    prompt.write_text("Verdict: {{VERDICT}}\nHead: {{HEAD}}\nBranch: {{BASE_BRANCH}}\n")
    said = r"unfilled {{SOME_WORD}}, {{HEAD}} and {{BASE_BRANCH}} \1 \g<0>"
    text = pc.render("prompt.md", VERDICT=said, HEAD="abc")
    assert text == f"Verdict: {said}\nHead: abc\nBranch: {pc.CFG.branch}\n", text


def test_a_placeholder_nobody_fills_still_stops_the_run():
    prompt.parent.mkdir(exist_ok=True)
    prompt.write_text("Verdict: {{VERDICT}}\nOther: {{NOBODY_FILLS_THIS}}\n")
    try:
        pc.render("prompt.md", VERDICT="fine")
    except RuntimeError as why:
        assert "NOBODY_FILLS_THIS" in str(why), why
    else:
        raise AssertionError("a prompt with an empty placeholder was used")


try:
    test_words_in_a_value_stay_as_they_are()
    test_a_placeholder_nobody_fills_still_stops_the_run()
finally:
    prompt.unlink(missing_ok=True)
    if prompt.parent.exists():
        prompt.parent.rmdir()
print("prompt values: PASS")
