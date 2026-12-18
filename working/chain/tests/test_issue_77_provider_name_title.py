"""Provider cards expose the full name when a heading is clipped."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
page = (ROOT / "chain" / "board" / "config.html").read_text(encoding="utf-8")

assert '<span class="nm" title="${esc(n)}">${esc(n)}</span>' in page, (
    "provider headings must expose the complete name on hover"
)

print("PASS")
