"""Spend compute stage details stay readable at phone widths."""
import pathlib
import re

root = pathlib.Path(__file__).resolve().parents[2]
page = (root / "chain/board/spend.html").read_text()
assert '<span class="compute-stages">' in page, "Spend does not isolate compute stage details"
assert re.search(
    r"@media\(max-width:520px\)\{\.r \.compute-stages\{[^}]*display:block[^}]*white-space:normal[^}]*overflow-wrap:anywhere[^}]*\}\}",
    page,
), "Spend compute stage details do not wrap onto a secondary row at phone widths"
print("PASS Spend compute stage details wrap onto a secondary row at phone widths")
