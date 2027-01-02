"""The shared UI shooter settles transitions and retries blank screenshots once."""

import json
import runpy
import sys
import tempfile
import types
from pathlib import Path


class Page:
    def __init__(self):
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


class PlaywrightTimeout(Exception):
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
sync_api.TimeoutError = PlaywrightTimeout
playwright = types.ModuleType("playwright")
playwright.sync_api = sync_api
sys.modules.update({"playwright": playwright, "playwright.sync_api": sync_api})
quality = types.ModuleType("screenshot_quality")
quality.one_minute_load_per_core = lambda: 4.25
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
    assert len(shots) == 6, f"expected six viewport/theme screenshots, got {len(shots)}"
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 12, f"expected one re-shoot per viewport/theme, got {len(captured)}"
    assert all(page.reloads == 1 for page in fake_browser.pages), "blank shots must reload once before re-shooting"
    assert all(shot["animations"] == "disabled" for shot in captured), "screenshots must disable animations"
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["retried"]) == 6 and not retries["blank"], retries

    fake_browser.pages.clear()
    quality.screenshot_color_count = lambda _path: 1
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        assert "blank screenshots after one retry" in str(error), error
    else:
        raise AssertionError("persistently blank screenshots must stop the UI shooter")
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["retried"]) == 6 and len(retries["blank"]) == 6, retries
    assert all(page.reloads == 1 for page in fake_browser.pages), "blank screenshots must not retry more than once"

    fake_browser.pages.clear()
    quality.screenshot_color_count = lambda _path: None  # a PNG this reader cannot decode is re-shot once, like a blank one
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except SystemExit as error:
        assert "format not checkable" in str(error), error
    else:
        raise AssertionError("uncheckable screenshots must stop the UI shooter")
    captured = [shot for page in fake_browser.pages for shot in page.shots]
    assert len(captured) == 12, f"uncheckable screenshot was not re-shot once: {len(captured)} shots"
    retries = json.loads((Path(tmp) / "screenshot-retries.json").read_text())
    assert len(retries["unchecked"]) == 6 and not retries["blank"], retries

original_goto = Page.goto
original_reload = Page.reload


def timed_out_reload(*_args, **_kwargs):
    raise PlaywrightTimeout("page.reload timed out")


Page.reload = timed_out_reload
quality.screenshot_color_count = lambda _path: 1
fake_browser.pages.clear()
with tempfile.TemporaryDirectory() as mixed_tmp:
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", mixed_tmp]
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except PlaywrightTimeout:
        pass
    else:
        raise AssertionError("a timed-out retry must still fail the screenshot command")
    reports = list(Path(mixed_tmp).glob("screenshot-attempt-*.json"))
    assert len(reports) == 1, f"the mixed screenshot run was not recorded: {reports}"
    attempt = json.loads(reports[0].read_text())
    assert attempt["status"] == "timeout" and attempt["operation"] == "reload", attempt
    assert attempt.get("screenshots_completed") == 1, attempt
Page.reload = original_reload


def timed_out_goto(*_args, **_kwargs):
    raise PlaywrightTimeout("page.goto timed out")


Page.goto = timed_out_goto
with tempfile.TemporaryDirectory() as timeout_tmp:
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", timeout_tmp]
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except PlaywrightTimeout:
        pass
    else:
        raise AssertionError("a timed-out navigation must still fail the screenshot command")
    reports = list(Path(timeout_tmp).glob("screenshot-attempt-*.json"))
    assert len(reports) == 1, f"the screenshot timeout was not recorded: {reports}"
    attempt = json.loads(reports[0].read_text())
    assert attempt["status"] == "timeout" and attempt["operation"] == "goto", attempt
    assert attempt["load_per_core"] == 4.25, attempt
Page.goto = original_goto

original_evaluate = Page.evaluate


def timed_out_overflow_evaluation(_self, script, *_args, **_kwargs):
    if "scrollWidth" in script:
        raise PlaywrightTimeout("overflow evaluation timed out")
    return original_evaluate(_self, script)


Page.evaluate = timed_out_overflow_evaluation
fake_browser.pages.clear()
with tempfile.TemporaryDirectory() as overflow_tmp:
    sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", overflow_tmp]
    try:
        runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
    except PlaywrightTimeout:
        pass
    else:
        raise AssertionError("a timed-out overflow check must still fail the screenshot command")
    reports = list(Path(overflow_tmp).glob("screenshot-attempt-*.json"))
    assert len(reports) == 1, f"the overflow timeout was not recorded: {reports}"
    attempt = json.loads(reports[0].read_text())
    assert attempt["status"] == "timeout" and attempt["operation"] == "evaluate", attempt
    assert attempt["load_per_core"] == 4.25, attempt
Page.evaluate = original_evaluate
