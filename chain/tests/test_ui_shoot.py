"""The shared UI shooter must finish CSS transitions before each screenshot."""

import json
import runpy
import sys
import tempfile
import types
from pathlib import Path


class Page:
    def __init__(self):
        self.shots = []

    def goto(self, *_args, **_kwargs):
        pass

    def wait_for_timeout(self, *_args):
        pass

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

    def new_context(self, **_kwargs):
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
sync_api.Error = Exception
sync_api.TimeoutError = TimeoutError
sync_api.sync_playwright = Playwright
playwright = types.ModuleType("playwright")
playwright.sync_api = sync_api
sys.modules.update({"playwright": playwright, "playwright.sync_api": sync_api})

with tempfile.TemporaryDirectory() as tmp:
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", tmp]
    runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    shots = json.loads((Path(tmp) / "overflow.json").read_text())
    assert len(shots) == 6, f"expected six viewport/theme screenshots, got {len(shots)}"
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 6, f"expected six screenshot calls, got {len(captured)}"
    assert all(shot["animations"] == "disabled" for shot in captured), "screenshots must disable animations"
