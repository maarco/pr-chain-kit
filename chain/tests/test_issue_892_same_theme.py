"""Identical dark and light UI screenshots must not count as two theme checks."""

import importlib.util
import json
import runpy
import struct
import sys
import tempfile
import types
import zlib
from pathlib import Path

import pytest

quality_path = Path(__file__).resolve().parents[1] / "screenshot_quality.py"
quality_spec = importlib.util.spec_from_file_location("screenshot_quality_issue_892", quality_path)
quality = importlib.util.module_from_spec(quality_spec)
quality_spec.loader.exec_module(quality)


def png(shift=0):
    def chunk(kind, payload):
        checksum = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)

    pixels = bytes(value for index in range(5) for value in (
        (index * 40 + shift) % 256, index * 35, index * 45
    ))
    header = struct.pack(">IIBBBBB", 5, 1, 8, 2, 0, 0, 0)
    image_data = chunk(b"IDAT", zlib.compress(b"\0" + pixels))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + image_data + chunk(b"IEND", b"")


def test_identical_dark_and_light_screenshots_are_problems():
    with tempfile.TemporaryDirectory() as directory:
        shots = Path(directory)
        image = png()
        (shots / "dialog-phone-dark.png").write_bytes(image)
        (shots / "dialog-phone-light.png").write_bytes(image)

        problems = quality.screenshot_problems(shots)

        assert set(problems) == {"dialog-phone-dark.png", "dialog-phone-light.png"}, problems
        assert all("identical" in reason for reason in problems.values()), problems


def test_different_theme_screenshots_are_not_same_theme_problems():
    with tempfile.TemporaryDirectory() as directory:
        shots = Path(directory)
        (shots / "dialog-phone-dark.png").write_bytes(png())
        (shots / "dialog-phone-light.png").write_bytes(png(1))

        assert not quality.screenshot_problems(shots)


def test_single_unthemed_screenshot_is_not_a_same_theme_problem():
    with tempfile.TemporaryDirectory() as directory:
        shots = Path(directory)
        (shots / "dialog-phone.png").write_bytes(png())

        assert not quality.screenshot_problems(shots)


def test_ui_shooter_collapses_identical_theme_captures():
    class Page:
        def on(self, *_args):
            pass

        def goto(self, *_args, **_kwargs):
            pass

        def wait_for_timeout(self, *_args):
            pass

        def evaluate(self, *_args):
            return False

        def screenshot(self, **kwargs):
            Path(kwargs["path"]).write_bytes(png())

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
    playwright = types.ModuleType("playwright")
    playwright.sync_api = sync_api
    screenshot_quality = types.ModuleType("screenshot_quality")
    screenshot_quality.screenshot_color_count = lambda _path: 5
    old_modules = {name: sys.modules.get(name) for name in ("playwright", "playwright.sync_api", "screenshot_quality")}
    old_argv = sys.argv

    try:
        sys.modules.update({
            "playwright": playwright,
            "playwright.sync_api": sync_api,
            "screenshot_quality": screenshot_quality,
        })
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            sys.argv = ["ui_shoot.py", "--url", "https://example.test", "--out", directory]
            runpy.run_path(str(Path(__file__).parents[1] / "ui_shoot.py"))

            expected = {f"home-{size}.png" for size in ("desktop", "tablet", "phone")}
            assert {path.name for path in output.glob("*.png")} == expected
            overflow = json.loads((output / "overflow.json").read_text())
            assert overflow["one theme"] == sorted(f"home-{size}" for size in ("desktop", "tablet", "phone"))
    finally:
        sys.argv = old_argv
        for name, module in old_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
