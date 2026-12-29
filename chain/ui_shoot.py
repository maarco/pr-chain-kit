"""Screenshot routes at configured desktop, tablet and phone sizes, dark and light, and measure horizontal overflow.
Run through: uv run -q --no-project --with playwright==1.62.0 python -I ui_shoot.py --url U --routes /,/x
             --out DIR --viewports NAME=WIDTHxHEIGHT,...
Copy this file and screenshot_quality.py next to your shots. Edit the copy when a state needs clicks (open a menu, type,
scroll): the page object is `pg`.
Writes <slug>-<size>-<theme>.png and overflow.json ({"<slug>-<size>-<theme>": true when the page scrolls sideways})."""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright
from screenshot_quality import screenshot_color_count


def parse_viewports(value):
    names = {"desktop", "tablet", "phone"}
    sizes = {}
    for item in value.split(","):
        name, equals, dimensions = item.partition("=")
        width_text, by, height_text = dimensions.partition("x")
        if not equals or not by or name not in names or name in sizes:
            raise argparse.ArgumentTypeError("expected desktop, tablet, and phone NAME=WIDTHxHEIGHT entries")
        try:
            width, height = int(width_text), int(height_text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid viewport dimensions for {name!r}") from None
        if width <= 0 or height <= 0:
            raise argparse.ArgumentTypeError(f"viewport dimensions for {name!r} must be positive")
        sizes[name] = (width, height)
    if set(sizes) != names:
        raise argparse.ArgumentTypeError("expected one desktop, one tablet, and one phone viewport")
    return sizes


def parse_waits(value):
    names = {"load", "theme"}
    waits = {}
    for item in value.split(","):
        name, equals, milliseconds = item.partition("=")
        if not equals or name not in names or name in waits:
            raise argparse.ArgumentTypeError("expected one load and one theme wait in milliseconds")
        try:
            wait = int(milliseconds)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid screenshot wait for {name!r}") from None
        if not 0 <= wait <= 60000:
            raise argparse.ArgumentTypeError(f"screenshot wait for {name!r} must be from 0 to 60000 milliseconds")
        waits[name] = wait
    if set(waits) != names:
        raise argparse.ArgumentTypeError("expected one load and one theme wait in milliseconds")
    return waits


ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--routes", default="/")
ap.add_argument("--out", required=True)
ap.add_argument("--viewports", type=parse_viewports, default=os.environ.get("PR_CHAIN_UI_VIEWPORTS"),
                metavar="NAME=WIDTHxHEIGHT,...")
ap.add_argument("--waits", type=parse_waits, default=os.environ.get("PR_CHAIN_UI_WAITS"), metavar="load=MS,theme=MS")
a = ap.parse_args()
if a.viewports is None:
    ap.error("set --viewports or PR_CHAIN_UI_VIEWPORTS")
if a.waits is None:
    ap.error("set --waits or PR_CHAIN_UI_WAITS")
SIZES = a.viewports
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
overflow = {}
retried = []
blank = []
unchecked = []
with sync_playwright() as p:
    br = p.chromium.launch()
    for route in [r for r in a.routes.split(",") if r]:
        slug = re.sub(r"[^a-z0-9]+", "-", route.lower()).strip("-") or "home"
        for size, (w, h) in SIZES.items():
            for theme in ("dark", "light"):
                ctx = br.new_context(viewport={"width": w, "height": h}, color_scheme=theme, has_touch=(size == "phone"))
                pg = ctx.new_page()
                pg.goto(a.url + route, wait_until="load")
                pg.wait_for_timeout(a.waits["load"])
                pg.evaluate(f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                pg.wait_for_timeout(a.waits["theme"])
                key = f"{slug}-{size}-{theme}"
                for attempt in range(2):
                    if attempt:
                        retried.append(key)
                        pg.reload(wait_until="load")
                        pg.wait_for_timeout(a.waits["load"])
                        pg.evaluate(f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                        pg.wait_for_timeout(a.waits["theme"])
                    overflow[key] = pg.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                    image = out / f"{key}.png"
                    pg.screenshot(path=str(image), animations="disabled")
                    count = screenshot_color_count(image)
                    if count is not None and count >= 5:  # None: a PNG this reader cannot decode is re-shot like a blank one
                        break
                    if attempt:
                        (unchecked if count is None else blank).append(key)
                ctx.close()
    br.close()
(out / "overflow.json").write_text(json.dumps(overflow, indent=1))
if retried:
    (out / "screenshot-retries.json").write_text(
        json.dumps({"retried": retried, "blank": blank, "unchecked": unchecked}, indent=1)
    )
print(json.dumps({"shots": len(overflow), "overflowing": [k for k, v in overflow.items() if v],
                  "retried": retried, "blank": blank, "unchecked": unchecked}))
if blank or unchecked:
    raise SystemExit("; ".join(part for part in (
        f"blank screenshots after one retry: {', '.join(blank)}" if blank else "",
        f"format not checkable after one retry (16-bit or interlaced PNG): {', '.join(unchecked)}" if unchecked else "",
    ) if part))
