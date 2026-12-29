"""Issue #694: screenshots wait for loading screens and report timeouts."""

import contextlib
import io
import json
import runpy
import sys
import tempfile
import types
from pathlib import Path


class PlaywrightTimeoutError(Exception):
    pass


class Page:
    def __init__(self, mode):
        self.mode = mode
        self.loading = mode != "ready"
        self.waits = []
        self.predicates = []
        self.delays = []
        self.shots = []

    def goto(self, *_args, **_kwargs):
        pass

    def wait_for_timeout(self, delay):
        self.delays.append(delay)

    def wait_for_function(self, predicate, *, timeout):
        self.waits.append(timeout)
        self.predicates.append(predicate)
        if self.mode == "settles":
            self.loading = False
            return True
        if self.mode == "timeout":
            raise PlaywrightTimeoutError("loading indicator did not disappear")
        if self.mode == "localized":
            assert "cargando" in predicate.lower(), "localized loading text must be detected"
            self.loading = False
            return True
        assert not self.loading, "page without a loading indicator must be ready"
        return True

    def reload(self, **_kwargs):
        pass

    def evaluate(self, *_args):
        return False

    def screenshot(self, **kwargs):
        self.shots.append((self.loading, kwargs))


class Context:
    def __init__(self, browser):
        self.browser = browser

    def new_page(self):
        page = Page(self.browser.mode)
        self.browser.pages.append(page)
        return page

    def close(self):
        pass


class Browser:
    def __init__(self, mode):
        self.mode = mode
        self.pages = []

    def new_context(self, **_kwargs):
        return Context(self)

    def close(self):
        pass


class Playwright:
    def __init__(self, browser):
        self.chromium = types.SimpleNamespace(launch=lambda: browser)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass


def run_shooter(mode):
    browser = Browser(mode)
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.TimeoutError = PlaywrightTimeoutError
    sync_api.sync_playwright = lambda: Playwright(browser)
    playwright = types.ModuleType("playwright")
    playwright.sync_api = sync_api
    quality = types.ModuleType("screenshot_quality")
    quality.screenshot_color_count = lambda _path: 5

    module_names = ("playwright", "playwright.sync_api", "screenshot_quality")
    previous = {name: sys.modules.get(name) for name in module_names}
    sys.modules.update({"playwright": playwright, "playwright.sync_api": sync_api,
                        "screenshot_quality": quality})
    output = io.StringIO()
    failure = None
    try:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(output):
            sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", tmp]
            try:
                runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))
            except SystemExit as error:
                failure = error
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return browser, output.getvalue(), failure


browser, result, failure = run_shooter("settles")
assert failure is None, failure
assert not any(loading for page in browser.pages for loading, _shot in page.shots), (
    "loading page was screenshotted before content appeared"
)
assert all(page.waits == [300_000] for page in browser.pages), browser.pages
assert all(
    "getComputedStyle(element).visibility" in page.predicates[0]
    and "style.visibility ===" not in page.predicates[0]
    for page in browser.pages
), "a visible loading child must not be hidden by an ancestor visibility rule"
assert '[aria-label*="loading" i]' in browser.pages[0].predicates[0], (
    "a visible spinner labelled Loading must keep the screenshot in loading state"
)
assert '[aria-label*="spinner" i]' in browser.pages[0].predicates[0]
assert '[class*="skeleton" i]' in browser.pages[0].predicates[0]
assert '"loading": []' in result, result

browser, result, failure = run_shooter("timeout")
assert failure is not None, "a page that never finishes loading must stop the shooter"
assert "loading screenshots after 300 seconds" in str(failure), failure
loading = json.loads(result.splitlines()[-1])["loading"]
assert len(loading) == 1, loading
assert all(name in result for name in loading), loading
assert all(page.shots and page.shots[0][0] for page in browser.pages), browser.pages
assert all(page.waits == [300_000] for page in browser.pages), browser.pages
assert len(browser.pages) == 1, "the shooter waited on more screenshots after the first timeout"

browser, _result, failure = run_shooter("ready")
assert failure is None, failure
assert all(page.delays == [1500, 300] for page in browser.pages), browser.pages
assert all(page.waits == [300_000] for page in browser.pages), browser.pages

browser, result, failure = run_shooter("localized")
assert failure is None, failure
assert not any(loading for page in browser.pages for loading, _shot in page.shots), (
    "localized loading page was screenshotted before content appeared"
)
assert '"loading": []' in result, result
print("Issue #694 loading screenshot checks: PASS")
