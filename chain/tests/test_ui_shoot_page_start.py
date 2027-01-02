"""The UI shooter explains blank pages that failed to start."""

import json
import runpy
import sys
import tempfile
import types
from pathlib import Path


class Request:
    def __init__(self, resource_type, url):
        self.resource_type = resource_type
        self.url = url
        self.failure = None


class Response:
    def __init__(self, request, status=200, content_type="text/html"):
        self.request = request
        self.status = status
        self.headers = {"content-type": content_type}


scenario = {"responses": [], "errors": []}


class Page:
    def __init__(self):
        self.shots = []
        self.reloads = 0
        self.handlers = {}

    def on(self, event, callback):
        self.handlers.setdefault(event, []).append(callback)

    def _load(self):
        for response in scenario["responses"]:
            for callback in self.handlers.get("response", []):
                callback(response)
        for error in scenario["errors"]:
            for callback in self.handlers.get("pageerror", []):
                callback(error)

    def goto(self, *_args, **_kwargs):
        self._load()

    def wait_for_timeout(self, *_args):
        pass

    def reload(self, **_kwargs):
        self.reloads += 1
        self._load()

    def evaluate(self, *_args):
        return False

    def screenshot(self, **kwargs):
        self.shots.append(kwargs)


class Context:
    def __init__(self, browser):
        self.browser = browser

    def new_page(self):
        page = Page()
        self.browser.pages.append(page)
        return page

    def close(self):
        pass


class Browser:
    def __init__(self):
        self.pages = []

    def new_context(self, **_kwargs):
        return Context(self)

    def close(self):
        pass


class Playwright:
    def __init__(self):
        self.browser = Browser()
        self.chromium = types.SimpleNamespace(launch=lambda: self.browser)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass


sync_api = types.ModuleType("playwright.sync_api")
sync_api.sync_playwright = Playwright
sync_api.TimeoutError = TimeoutError
playwright = types.ModuleType("playwright")
playwright.sync_api = sync_api
sys.modules.update({"playwright": playwright, "playwright.sync_api": sync_api})
quality = types.ModuleType("screenshot_quality")
quality.one_minute_load_per_core = lambda: 0.0
quality.screenshot_color_count = lambda _path: 1
sys.modules["screenshot_quality"] = quality


def run_shooter(route, output_dir):
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--routes", route, "--out", output_dir]
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        return str(error)
    raise AssertionError("persistently blank screenshots must stop the UI shooter")


with tempfile.TemporaryDirectory() as tmp:
    scenario["responses"] = [
        Response(Request("script", "https://example.test/settings/assets/app.js"))
    ]
    scenario["errors"] = []
    message = run_shooter("/settings/providers", tmp)
    assert "blank screenshots after one retry" in message, message
    assert "/settings/providers" in message, message
    assert "/settings/assets/app.js" in message, message
    assert "address may not exist" in message, message
    assert "open this screen with clicks in a copy of the script" in message, message
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    key = "settings-providers-desktop-dark"
    reason = retries["blank_reasons"][key]
    assert "/settings/assets/app.js" in reason, reason
    assert "/settings/providers" in reason, reason
    assert reason in message, message

with tempfile.TemporaryDirectory() as tmp:
    scenario["responses"] = []
    scenario["errors"] = []
    message = run_shooter("/", tmp)
    assert "blank screenshots after one retry" in message, message
    assert "address may not exist" not in message, message
