"""The UI shooter includes only the first browser page error in blank diagnostics."""

import json
import runpy
import sys
import tempfile
import types
from pathlib import Path


class Request:
    def __init__(self, resource_type, url, failure=None):
        self.resource_type = resource_type
        self.url = url
        self.failure = failure


class Response:
    def __init__(self, request, status, content_type):
        self.request = request
        self.status = status
        self.headers = {"content-type": content_type}


scenario = {
    "responses": [Response(Request("stylesheet", "https://example.test/assets/theme.css"), 404, "text/css")],
    "failed": [Request("script", "https://example.test/assets/extra.js", "net::ERR_FAILED")],
    "errors": ["first page error", "later page error"],
}


class Page:
    def __init__(self):
        self.handlers = {}

    def on(self, event, callback):
        self.handlers.setdefault(event, []).append(callback)

    def goto(self, *_args, **_kwargs):
        for response in scenario["responses"]:
            for callback in self.handlers.get("response", []):
                callback(response)
        for request in scenario["failed"]:
            for callback in self.handlers.get("requestfailed", []):
                callback(request)
        for error in scenario["errors"]:
            for callback in self.handlers.get("pageerror", []):
                callback(error)

    def wait_for_timeout(self, *_args):
        pass

    def reload(self, **_kwargs):
        self.goto()

    def evaluate(self, *_args):
        return False

    def screenshot(self, **_kwargs):
        pass


class Context:
    def new_page(self):
        return Page()

    def close(self):
        pass


class Browser:
    def new_context(self, **_kwargs):
        return Context()

    def close(self):
        pass


class Playwright:
    def __init__(self):
        self.chromium = types.SimpleNamespace(launch=Browser)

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


with tempfile.TemporaryDirectory() as tmp:
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--routes", "/profile", "--out", tmp]
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        message = str(error)
    else:
        raise AssertionError("persistently blank screenshots must stop the UI shooter")

    assert "first page error" in message, message
    assert "later page error" not in message, message
    assert "address may not exist" in message and "/profile" in message, message
    assert "stylesheet /assets/theme.css returned HTTP 404" in message, message
    assert "script /assets/extra.js failed (net::ERR_FAILED)" in message, message
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    reason = retries["blank_reasons"]["profile-desktop-dark"]
    assert "page error: first page error" in reason, reason
    assert "later page error" not in reason, reason
    assert reason.count("stylesheet /assets/theme.css") == 1, reason
    assert reason.count("script /assets/extra.js") == 1, reason
