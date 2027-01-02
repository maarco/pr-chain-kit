"""The UI review prompt copies screenshot helpers from the kit into an external stage folder."""

import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import types

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()

with tempfile.TemporaryDirectory(prefix="ui-review-support-") as tmp:
    os.environ["KIT_WORK"] = tmp
    loader = importlib.machinery.SourceFileLoader("prchain_ui_review_support", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)

    target = Path(tmp) / "external-repo"
    target.mkdir()
    stage = Path(tmp) / "stage"
    stage.mkdir()
    quality = Path(pc.config.CHAIN_DIR) / "screenshot_quality.py"
    quality_value = Path(getattr(pc, "UI_SHOOT_QUALITY", quality))
    assert quality_value.resolve() == quality.resolve(), quality_value
    assert quality.is_file(), quality
    assert not (target / "chain").exists(), "external repo must not have a chain folder"

    def render(shooter):
        return pc.render(
            "ui-review.md", PR=1, HEAD="head", MAIN="main", WT=str(target), DIR=str(stage),
            UI_FILES="index.html", STACK_URL="http://127.0.0.1:8000", SHOTS=str(stage / "shots"),
            TERM_SHOTS="", TERM_SHOOT="", UI_SHOOT=str(shooter), UI_SHOOT_QUALITY=str(quality_value),
            CALLS=50, CALLS_SOFT=40, SCRATCH_HOME="/scratch", PY="python3", SRC=str(target), FIXER_EVIDENCE="",
        )

    rendered = render(pc.CFG.ui_shoot_script)
    custom_shooter = target / "custom-shoot.py"
    custom_shooter.write_text("# custom shooter without screenshot_quality\n", encoding="utf-8")
    custom_rendered = render(custom_shooter)
    assert str(quality) in rendered, "default shooter copy must point at the kit's quality helper"
    assert str(target / "chain/screenshot_quality.py") not in rendered
    assert "when that shooter imports `screenshot_quality`" in custom_rendered
    assert str(custom_shooter) in custom_rendered
    assert str(quality) in custom_rendered, "custom shooter must be able to copy the kit's helper"

    shutil.copy2(pc.CFG.ui_shoot_script, stage / "ui_shoot.py")
    shutil.copy2(quality_value, stage / "screenshot_quality.py")
    old_argv = sys.argv
    old_playwright = sys.modules.get("playwright")
    old_sync_api = sys.modules.get("playwright.sync_api")
    old_quality = sys.modules.pop("screenshot_quality", None)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: None
    sync_api.TimeoutError = TimeoutError
    playwright = types.ModuleType("playwright")
    playwright.sync_api = sync_api
    sys.modules.update({"playwright": playwright, "playwright.sync_api": sync_api})
    try:
        sys.argv = ["ui_shoot.py", "--help"]
        try:
            runpy.run_path(str(stage / "ui_shoot.py"))
        except SystemExit as error:
            assert error.code == 0, error
        else:
            raise AssertionError("copied shooter did not show its command help")
        assert Path(sys.modules["screenshot_quality"].__file__).resolve() == (stage / "screenshot_quality.py").resolve()
    finally:
        sys.argv = old_argv
        sys.modules.pop("screenshot_quality", None)
        if old_quality is not None:
            sys.modules["screenshot_quality"] = old_quality
        if old_playwright is None:
            sys.modules.pop("playwright", None)
        else:
            sys.modules["playwright"] = old_playwright
        if old_sync_api is None:
            sys.modules.pop("playwright.sync_api", None)
        else:
            sys.modules["playwright.sync_api"] = old_sync_api

print("issue 1042 UI review support path: PASS")
