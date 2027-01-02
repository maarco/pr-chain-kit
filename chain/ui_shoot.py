"""Screenshot routes at 1440x900, 820x1180 and 390x844, dark and light, and measure horizontal overflow.
Run through: uv run -q --no-project --with playwright==1.62.0 python -I ui_shoot.py --url U --routes /,/x --out DIR
Copy this file and screenshot_quality.py next to your shots. Edit the copy when a state needs clicks (open a menu, type,
scroll): the page object is `pg`.
Writes <slug>-<size>-<theme>.png and overflow.json ({"<slug>-<size>-<theme>": true when the page scrolls sideways})."""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import sync_playwright
from screenshot_quality import screenshot_color_count

SIZES = {"desktop": (1440, 900), "tablet": (820, 1180), "phone": (390, 844)}

ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--routes", default="/")
ap.add_argument("--out", required=True)
a = ap.parse_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
overflow = {}
retried = []
blank = []
unchecked = []
skipped_light = []
blank_reasons = {}
with sync_playwright() as p:
    br = p.chromium.launch()
    for route in [r for r in a.routes.split(",") if r]:
        slug = re.sub(r"[^a-z0-9]+", "-", route.lower()).strip("-") or "home"
        for size, (w, h) in SIZES.items():
            for theme in ("dark", "light"):
                ctx = br.new_context(viewport={"width": w, "height": h}, color_scheme=theme, has_touch=(size == "phone"))
                pg = ctx.new_page()
                diagnostics = {"resources": [], "page_error": None}

                def remember_resource(request, detail, page_diagnostics=diagnostics):
                    if request.resource_type not in ("script", "stylesheet"):
                        return
                    resource_path = urlsplit(request.url).path or request.url.split("?", 1)[0]
                    diagnostic = f"{request.resource_type} {resource_path} {detail}"
                    if diagnostic not in page_diagnostics["resources"]:
                        page_diagnostics["resources"].append(diagnostic)

                def response_received(response):
                    request = response.request
                    if request.resource_type not in ("script", "stylesheet"):
                        return
                    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    problems = []
                    if response.status >= 400:
                        problems.append(f"HTTP {response.status}")
                    if content_type == "text/html":
                        problems.append("text/html")
                    if problems:
                        remember_resource(request, f"returned {' as '.join(problems)}")

                def request_failed(request):
                    remember_resource(request, f"failed ({request.failure or 'request failed'})")

                def page_error(error, page_diagnostics=diagnostics):
                    if page_diagnostics["page_error"] is None:
                        page_diagnostics["page_error"] = str(error)

                pg.on("response", response_received)
                pg.on("requestfailed", request_failed)
                pg.on("pageerror", page_error)
                pg.goto(a.url + route, wait_until="load")
                pg.wait_for_timeout(1500)
                pg.evaluate(f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                pg.wait_for_timeout(300)
                key = f"{slug}-{size}-{theme}"
                for attempt in range(2):
                    if attempt:
                        retried.append(key)
                        pg.reload(wait_until="load")
                        pg.wait_for_timeout(1500)
                        pg.evaluate(f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                        pg.wait_for_timeout(300)
                    light_background = pg.evaluate("""() => {
                        const canvas = document.createElement('canvas');
                        canvas.width = canvas.height = 1;
                        const context = canvas.getContext('2d');
                        const root = getComputedStyle(document.documentElement).backgroundColor;
                        const body = getComputedStyle(document.body).backgroundColor;
                        context.fillStyle = '#fff';
                        context.fillRect(0, 0, 1, 1);
                        if (root !== 'rgba(0, 0, 0, 0)') {
                            context.fillStyle = root;
                            context.fillRect(0, 0, 1, 1);
                        }
                        if (body !== 'rgba(0, 0, 0, 0)') {
                            context.fillStyle = body;
                            context.fillRect(0, 0, 1, 1);
                        }
                        if (root === 'rgba(0, 0, 0, 0)' && body === 'rgba(0, 0, 0, 0)') {
                            let layer = document.elementFromPoint(1, 1);
                            while (layer) {
                                const background = getComputedStyle(layer).backgroundColor;
                                if (background !== 'rgba(0, 0, 0, 0)') {
                                    context.fillStyle = background;
                                    context.fillRect(0, 0, 1, 1);
                                    break;
                                }
                                layer = layer.parentElement;
                            }
                        }
                        const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
                        const linear = value => {
                            const channel = value / 255;
                            return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
                        };
                        return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue) > 0.5;
                    }""")
                    image = out / f"{key}.png"
                    if theme == "light" and not light_background:
                        image.unlink(missing_ok=True)
                        overflow.pop(key, None)
                        skipped_light.append(key)
                        break
                    if theme == "dark" and light_background:
                        image.unlink(missing_ok=True)
                        overflow.pop(key, None)
                        raise RuntimeError(f"{key}: expected a dark background before capture")
                    overflow[key] = pg.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                    pg.screenshot(path=str(image), animations="disabled")
                    count = screenshot_color_count(image)
                    if count is not None and count >= 5:  # None: a PNG this reader cannot decode is re-shot like a blank one
                        break
                    if attempt:
                        if count is None:
                            unchecked.append(key)
                        else:
                            blank.append(key)
                            reasons = diagnostics["resources"][:]
                            if diagnostics["page_error"]:
                                reasons.append(f"page error: {diagnostics['page_error']}")
                            if reasons:
                                blank_reasons[key] = (
                                    f"{'; '.join(reasons)}. The address may not exist ({route}); "
                                    "open this screen with clicks in a copy of the script."
                                )
                ctx.close()
    br.close()
(out / "overflow.json").write_text(json.dumps(overflow, indent=1))
if retried:
    (out / "screenshot-retries.json").write_text(
        json.dumps({"retried": retried, "blank": blank, "unchecked": unchecked,
                    "blank_reasons": blank_reasons}, indent=1)
    )
print(json.dumps({"shots": len(overflow), "overflowing": [k for k, v in overflow.items() if v],
                  "retried": retried, "blank": blank, "unchecked": unchecked,
                  "blank_reasons": blank_reasons, "skipped_light": skipped_light}))
if blank or unchecked:
    reported_blank = [f"{key} ({blank_reasons[key]})" if key in blank_reasons else key for key in blank]
    raise SystemExit("; ".join(part for part in (
        f"blank screenshots after one retry: {', '.join(reported_blank)}" if blank else "",
        f"format not checkable after one retry (16-bit or interlaced PNG): {', '.join(unchecked)}" if unchecked else "",
    ) if part))
