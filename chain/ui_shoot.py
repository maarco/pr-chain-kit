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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from screenshot_quality import screenshot_color_count

SIZES = {"desktop": (1440, 900), "tablet": (820, 1180), "phone": (390, 844)}

LOADING_GONE = r"""() => {
    const visible = (element) => {
        if (!element) return false;
        const visibility = getComputedStyle(element).visibility;
        if (visibility === "hidden" || visibility === "collapse") return false;
        for (let node = element; node; node = node.parentElement) {
            const style = getComputedStyle(node);
            if (style.display === "none" || Number(style.opacity) === 0) return false;
        }
        const rect = element.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0 &&
            rect.left < innerWidth && rect.top < innerHeight;
    };
    const text = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (text.nextNode()) {
        const message = (text.currentNode.nodeValue || "").trim();
        // Text-only messages need a loading token; an ellipsis alone is common static copy.
        const loadingRoot = /^(?:loading|cargando|carregando|chargement|caricamento|lade|lädt|wird geladen|(?:[\p{L}\p{N}_-]+\s+){1,2}werden geladen|(?:正在)?(?:加载|載入)[\p{L}\p{N}_-]*)/iu;
        const loadingWords = "(?:loading|cargando|carregando|chargement|caricamento|lade|lädt|wird geladen|(?:[\\p{L}\\p{N}_-]+\\s+){1,2}werden geladen|(?:正在)?(?:加载|載入)[\\p{L}\\p{N}_-]*)";
        const statusWords = "[\\p{L}\\p{N}_-]+(?:\\s+[\\p{L}\\p{N}_-]+){0,2}";
        const progress = "\\(?\\d{1,3}(?:\\.\\d+)?%?\\)?";
        const completionStatus = new RegExp(`^${loadingWords}\\s+(?:complete|completed|done|finished|ready|successful)(?:[.!?…]|\\.{3})?(?:\\s+${progress})?$`, "iu").test(message);
        const loadingWithEllipsis = new RegExp(`^${loadingWords}(?:\\s+${statusWords})?(?:…|\\.{3})(?:\\s+${progress})?$`, "iu").test(message);
        const loadingWithProgress = new RegExp(`^${loadingWords}(?:\\s+${statusWords})?\\s+${progress}$`, "iu").test(message);
        const shortLoadingStatus = new RegExp(`^${loadingWords}[.!?]?$`, "iu").test(message) ||
            /^loading folders$/iu.test(message) ||
            (!completionStatus && (loadingWithEllipsis || loadingWithProgress));
        const explicitLoadingStatus = loadingRoot.test(message) &&
            /(?:please\s+wait|while\s+we\s+(?:check|load)|this\s+(?:may|can)\s+take)\b/i.test(message);
        const loadingMessage = shortLoadingStatus || explicitLoadingStatus;
        if (loadingMessage && visible(text.currentNode.parentElement)) return false;
    }
    const selectors = '[aria-busy="true"],[role="progressbar"],[aria-label*="loading" i],' +
        '[aria-label*="spinner" i],[data-loading="true"],[data-skeleton],' +
        '[class*="loading" i],[class*="loader" i],[class*="spin" i],' +
        '[class*="skeleton" i],[class*="shimmer" i],' +
        '[class*="animate-pulse"],[class*="animate-spin"]';
    return !Array.from(document.querySelectorAll(selectors)).some(visible);
}"""


LOADING_WAIT = 300  # seconds; one page load kept a busy computer working for more than a minute


def wait_for_content(pg):
    try:
        pg.wait_for_function(LOADING_GONE, timeout=LOADING_WAIT * 1000)
    except PlaywrightTimeoutError:
        return False
    return True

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
loading = []
with sync_playwright() as p:
    br = p.chromium.launch()
    for route in [r for r in a.routes.split(",") if r]:
        slug = re.sub(r"[^a-z0-9]+", "-", route.lower()).strip("-") or "home"
        for size, (w, h) in SIZES.items():
            for theme in ("dark", "light"):
                ctx = br.new_context(viewport={"width": w, "height": h}, color_scheme=theme, has_touch=(size == "phone"))
                pg = ctx.new_page()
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
                    is_loading = not wait_for_content(pg)
                    if is_loading:
                        loading.append(key)
                    overflow[key] = pg.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                    image = out / f"{key}.png"
                    pg.screenshot(path=str(image), animations="disabled")
                    count = screenshot_color_count(image)
                    if is_loading:
                        break
                    if count is not None and count >= 5:  # None: a PNG this reader cannot decode is re-shot like a blank one
                        break
                    if attempt:
                        (unchecked if count is None else blank).append(key)
                ctx.close()
                if loading:
                    break
            if loading:
                break
        if loading:
            break
    br.close()
(out / "overflow.json").write_text(json.dumps(overflow, indent=1))
if retried or loading:
    (out / "screenshot-retries.json").write_text(
        json.dumps({"retried": retried, "blank": blank, "unchecked": unchecked, "loading": loading}, indent=1)
    )
print(json.dumps({"shots": len(overflow), "overflowing": [k for k, v in overflow.items() if v],
                  "retried": retried, "blank": blank, "unchecked": unchecked, "loading": loading}))
if blank or unchecked or loading:
    raise SystemExit("; ".join(part for part in (
        f"blank screenshots after one retry: {', '.join(blank)}" if blank else "",
        f"format not checkable after one retry (16-bit or interlaced PNG): {', '.join(unchecked)}" if unchecked else "",
        f"loading screenshots after {LOADING_WAIT} seconds: {', '.join(loading)}" if loading else "",
    ) if part))
