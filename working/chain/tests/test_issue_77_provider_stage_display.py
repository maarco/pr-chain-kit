"""A saved provider assignment must not select its command option too."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
page = (ROOT / "chain" / "board" / "config.html").read_text(encoding="utf-8")

assert "byProvider===n?' selected':''" in page, "the matching provider option must be selected"
assert (
    "byProvider===undefined&&v==='cmd:'+n?' selected':''" in page
), "a provider assignment must not also select its matching command option"

print("PASS")
