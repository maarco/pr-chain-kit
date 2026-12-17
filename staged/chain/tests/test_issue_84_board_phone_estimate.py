"""Issue 84 budget estimates wrap in narrow issue lists."""
import pathlib
import re

root = pathlib.Path(__file__).resolve().parents[2]
page = (root / "chain/board/issues.html").read_text()
assert '<span class="budget">budget estimate: model ' in page, "issue list estimate has no wrapping element"
assert re.search(r"@media\(max-width:520px\)\{\.row \.s\{[^}]*\}\.row \.budget\{[^}]*display:block[^}]*overflow-wrap:anywhere\}\}", page), (
    "issue list estimate does not wrap at phone width"
)
print("PASS issue budget estimate wraps in the phone list")
