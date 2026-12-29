"""The shared UI shooter settles transitions and retries blank screenshots once."""

import json
import os
import runpy
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch


class Page:
    def __init__(self):
        self.shots = []
        self.reloads = 0
        self.waits = []

    def goto(self, *_args, **_kwargs):
        pass

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)

    def reload(self, **_kwargs):
        self.reloads += 1

    def evaluate(self, *_args):
        return False

    def screenshot(self, **kwargs):
        self.shots.append(kwargs)


class Context:
    def __init__(self, browser):
        self.browser = browser

    def new_page(self):
        self.page = Page()
        self.browser.pages.append(self.page)
        return self.page

    def close(self):
        pass


class Browser:
    def __init__(self):
        self.pages = []
        self.viewports = []

    def new_context(self, **kwargs):
        self.viewports.append(kwargs["viewport"])
        return Context(self)

    def close(self):
        pass


fake_browser = Browser()


class Playwright:
    def __init__(self):
        self.chromium = types.SimpleNamespace(launch=lambda: fake_browser)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass


sync_api = types.ModuleType("playwright.sync_api")
sync_api.sync_playwright = Playwright
playwright = types.ModuleType("playwright")
playwright.sync_api = sync_api
sys.modules.update({"playwright": playwright, "playwright.sync_api": sync_api})
quality = types.ModuleType("screenshot_quality")
quality_calls = {}


def color_count(path):
    key = str(path)
    quality_calls[key] = quality_calls.get(key, 0) + 1
    return 1 if quality_calls[key] == 1 else 5


quality.screenshot_color_count = color_count
sys.modules["screenshot_quality"] = quality

with tempfile.TemporaryDirectory() as tmp:
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", tmp]
    viewport_setting = "desktop=640x480,tablet=700x900,phone=320x640"
    wait_setting = "load=1200,theme=250"
    with patch.dict(os.environ, {"PR_CHAIN_UI_VIEWPORTS": viewport_setting, "PR_CHAIN_UI_WAITS": wait_setting}):
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    shots = json.loads((Path(tmp) / "overflow.json").read_text())
    assert len(shots) == 6, f"expected six viewport/theme screenshots, got {len(shots)}"
    expected_viewports = [{"width": 640, "height": 480}, {"width": 700, "height": 900},
                          {"width": 320, "height": 640}]
    assert fake_browser.viewports == [viewport for viewport in expected_viewports for _ in range(2)], fake_browser.viewports
    assert all(page.waits == [1200, 250, 1200, 250] for page in fake_browser.pages), [page.waits for page in fake_browser.pages]
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 12, f"expected one re-shoot per viewport/theme, got {len(captured)}"
    assert all(page.reloads == 1 for page in fake_browser.pages), "blank shots must reload once before re-shooting"
    assert all(shot["animations"] == "disabled" for shot in captured), "screenshots must disable animations"
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["retried"]) == 6 and not retries["blank"], retries

    fake_browser.pages.clear()
    fake_browser.viewports.clear()
    quality.screenshot_color_count = lambda _path: 1
    try:
        with patch.dict(os.environ, {"PR_CHAIN_UI_VIEWPORTS": viewport_setting, "PR_CHAIN_UI_WAITS": wait_setting}):
            runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        assert "blank screenshots after one retry" in str(error), error
    else:
        raise AssertionError("persistently blank screenshots must stop the UI shooter")
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["retried"]) == 6 and len(retries["blank"]) == 6, retries
    assert all(page.reloads == 1 for page in fake_browser.pages), "blank screenshots must not retry more than once"

    fake_browser.pages.clear()
    fake_browser.viewports.clear()
    quality.screenshot_color_count = lambda _path: None  # a PNG this reader cannot decode is re-shot once, like a blank one
    try:
        with patch.dict(os.environ, {"PR_CHAIN_UI_VIEWPORTS": viewport_setting, "PR_CHAIN_UI_WAITS": wait_setting}):
            runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        assert "format not checkable" in str(error), error
    else:
        raise AssertionError("uncheckable screenshots must stop the UI shooter")
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 12, f"uncheckable screenshot was not re-shot once: {len(captured)} shots"
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["unchecked"]) == 6 and not retries["blank"], retries
