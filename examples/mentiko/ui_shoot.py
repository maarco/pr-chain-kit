"""Screenshot routes at 1440x900, 820x1180 and 390x844, dark and light, and measure horizontal overflow (mentiko).
Run through: uv run -q --no-project --with playwright==1.62.0 python -I ui_shoot.py --url U --routes /,/x --out DIR
Same output as the kit's chain/ui_shoot.py: <slug>-<size>-<theme>.png and overflow.json. Differences, both for a
`next dev` stack, where a route can take minutes to compile on its first visit:
- each route loads once, and every page action gets a 5 minute timeout, then the six shots change viewport and theme on that page;
- it waits until the page shows content and the client session check ("Checking session...") is gone;
- it closes the first-run setup dialog a fresh fixture user gets ("I'll explore first").
Copy this file next to your shots and edit it when a state needs clicks (open a menu, type, scroll): the page object is `pg`."""
import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

SIZES = {"desktop": (1440, 900), "tablet": (820, 1180), "phone": (390, 844)}
LOAD_MS = 300_000

ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--routes", default="/")
ap.add_argument("--out", required=True)
a = ap.parse_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
overflow = {}
failed = {}  # route -> why it could not load; the reviewer reports it instead of the run dying
with sync_playwright() as p:
    br = p.chromium.launch()
    for route in [r for r in a.routes.split(",") if r]:
        slug = re.sub(r"[^a-z0-9]+", "-", route.lower()).strip("-") or "home"
        ctx = br.new_context(viewport={"width": 1440, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(LOAD_MS)  # screenshots wait on web fonts, which `next dev` also serves slowly
        # not "load": on a busy dev stack some subresource can hold the load event for minutes; content is the signal
        try:
            pg.goto(a.url + route, wait_until="domcontentloaded", timeout=LOAD_MS)
        except PlaywrightError as e:
            failed[route] = str(e).splitlines()[0][:200]
            ctx.close()
            continue
        try:
            pg.wait_for_function("(t => t.length > 40 && !t.includes('Checking session'))(document.body.innerText.trim())",
                                 timeout=LOAD_MS)
        except PlaywrightTimeoutError as e:
            failed[route] = f"content wait timed out: {str(e).splitlines()[0][:150]}"
        # a fresh user gets the first-run setup dialog over every page; its own dismiss button only hides it client-side
        skip = pg.get_by_role("button", name=re.compile("explore first", re.IGNORECASE))
        if skip.count():
            skip.first.click()
        pg.wait_for_timeout(1500)
        for size, (w, h) in SIZES.items():
            pg.set_viewport_size({"width": w, "height": h})
            for theme in ("dark", "light"):
                pg.emulate_media(color_scheme=theme)
                pg.evaluate(f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                pg.wait_for_timeout(500)
                key = f"{slug}-{size}-{theme}"
                overflow[key] = pg.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                pg.screenshot(path=str(out / f"{key}.png"), animations="disabled")
        ctx.close()
    br.close()
(out / "overflow.json").write_text(json.dumps(overflow, indent=1))
print(json.dumps({"shots": len(overflow), "overflowing": [k for k, v in overflow.items() if v], "failed": failed}))
