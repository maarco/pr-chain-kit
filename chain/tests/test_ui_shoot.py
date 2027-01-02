"""The shared UI shooter settles transitions and retries blank screenshots once."""

import json
import runpy
import sys
import tempfile
import types
from pathlib import Path


class Page:
    def __init__(self, browser, theme):
        self.browser = browser
        self.theme = theme
        self.shots = []
        self.reloads = 0

    def on(self, *_args):
        pass

    def goto(self, *_args, **_kwargs):
        pass

    def wait_for_timeout(self, *_args):
        pass

    def reload(self, **_kwargs):
        self.reloads += 1

    def evaluate(self, expression):
        if "scrollWidth" in expression:
            return False
        if "backgroundColor" in expression:
            if self.browser.wrapper_background:
                if "elementFromPoint" in expression:
                    return self.theme == "light"
                return True
            return self.theme == "light" and self.browser.light_background
        return None

    def screenshot(self, **kwargs):
        self.shots.append(kwargs)


class Context:
    def __init__(self, browser, theme):
        self.browser = browser
        self.theme = theme

    def new_page(self):
        self.page = Page(self.browser, self.theme)
        self.browser.pages.append(self.page)
        return self.page

    def close(self):
        pass


class Browser:
    def __init__(self):
        self.pages = []
        self.light_background = False
        self.wrapper_background = False

    def new_context(self, *, color_scheme, **_kwargs):
        return Context(self, color_scheme)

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
    runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    shots = json.loads((Path(tmp) / "overflow.json").read_text())
    assert len(shots) == 3, f"dark-only pages must produce three viewport screenshots, got {len(shots)}"
    assert all(name.endswith("-dark") for name in shots), shots
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 6, f"expected one re-shoot per dark viewport, got {len(captured)}"
    assert all(Path(shot["path"]).name.endswith("-dark.png") for shot in captured), captured
    assert all(page.reloads == 1 for page in fake_browser.pages if page.shots), "blank shots must reload once before re-shooting"
    assert all(shot["animations"] == "disabled" for shot in captured), "screenshots must disable animations"
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["retried"]) == 3 and not retries["blank"], retries

    fake_browser.pages.clear()
    fake_browser.light_background = True
    runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    shots = json.loads((Path(tmp) / "overflow.json").read_text())
    assert len(shots) == 6, f"pages with a verified light background must keep both themes, got {len(shots)}"
    assert any(name.endswith("-light") for name in shots), shots

    fake_browser.pages.clear()
    fake_browser.wrapper_background = True
    runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    shots = json.loads((Path(tmp) / "overflow.json").read_text())
    assert len(shots) == 6, f"nested app backgrounds must be detected in both themes, got {len(shots)}"
    assert any(name.endswith("-dark") for name in shots) and any(name.endswith("-light") for name in shots), shots

    fake_browser.pages.clear()
    fake_browser.wrapper_background = False
    fake_browser.light_background = False
    quality.screenshot_color_count = lambda _path: 1
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        assert "blank screenshots after one retry" in str(error), error
    else:
        raise AssertionError("persistently blank screenshots must stop the UI shooter")
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["retried"]) == 3 and len(retries["blank"]) == 3, retries
    assert all(page.reloads == 1 for page in fake_browser.pages if page.shots), "blank screenshots must not retry more than once"

    fake_browser.pages.clear()
    quality.screenshot_color_count = lambda _path: None  # a PNG this reader cannot decode is re-shot once, like a blank one
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        assert "format not checkable" in str(error), error
    else:
        raise AssertionError("uncheckable screenshots must stop the UI shooter")
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 6, f"uncheckable screenshot was not re-shot once: {len(captured)} shots"
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["unchecked"]) == 3 and not retries["blank"], retries
