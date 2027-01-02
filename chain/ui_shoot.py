"""Screenshot routes at 1440x900, 820x1180 and 390x844, dark and light, and measure horizontal overflow.
Run through: uv run -q --no-project --with playwright==1.62.0 python -I ui_shoot.py --url U --routes /,/x --out DIR
Copy this file and screenshot_quality.py next to your shots. Edit the copy when a state needs clicks (open a menu, type,
scroll): the page object is `pg`.
Writes <slug>-<size>-<theme>.png and overflow.json ({"<slug>-<size>-<theme>": true when the page scrolls sideways})."""
import argparse
import json
import os
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright
from screenshot_quality import one_minute_load_per_core, screenshot_color_count

SIZES = {"desktop": (1440, 900), "tablet": (820, 1180), "phone": (390, 844)}

ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--routes", default="/")
ap.add_argument("--out", required=True)
a = ap.parse_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
attempt_path = out / f"screenshot-attempt-{os.getpid()}-{uuid.uuid4().hex}.json"
attempt_info = {"status": "running", "operation": "", "load_per_core": None, "screenshots_completed": 0}


def save_attempt(status, operation="", load=None):
    attempt_info.update(status=status, operation=operation, load_per_core=load)
    attempt_path.write_text(json.dumps(attempt_info), encoding="utf-8")


def page_call(operation, function, *args, **kwargs):
    try:
        result = function(*args, **kwargs)
        if operation == "screenshot":
            attempt_info["screenshots_completed"] += 1
            save_attempt("running", operation)
        return result
    except PlaywrightTimeout:
        save_attempt("timeout", operation, one_minute_load_per_core())
        raise
    except Exception:
        save_attempt("failed", operation)
        raise


save_attempt("running")
overflow = {}
retried = []
blank = []
unchecked = []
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
                page_call("goto", pg.goto, a.url + route, wait_until="load")
                page_call("wait", pg.wait_for_timeout, 1500)
                page_call("evaluate", pg.evaluate,
                          f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                page_call("wait", pg.wait_for_timeout, 300)
                key = f"{slug}-{size}-{theme}"
                for attempt in range(2):
                    if attempt:
                        retried.append(key)
                        page_call("reload", pg.reload, wait_until="load")
                        page_call("wait", pg.wait_for_timeout, 1500)
                        page_call("evaluate", pg.evaluate,
                                  f"document.documentElement.classList.toggle('dark', {str(theme == 'dark').lower()})")
                        page_call("wait", pg.wait_for_timeout, 300)
                    overflow[key] = page_call(
                        "evaluate", pg.evaluate, "document.documentElement.scrollWidth > window.innerWidth"
                    )
                    image = out / f"{key}.png"
                    page_call("screenshot", pg.screenshot, path=str(image), animations="disabled")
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
                  "blank_reasons": blank_reasons}))
save_attempt("completed")
if blank or unchecked:
    reported_blank = [f"{key} ({blank_reasons[key]})" if key in blank_reasons else key for key in blank]
    raise SystemExit("; ".join(part for part in (
        f"blank screenshots after one retry: {', '.join(reported_blank)}" if blank else "",
        f"format not checkable after one retry (16-bit or interlaced PNG): {', '.join(unchecked)}" if unchecked else "",
    ) if part))
