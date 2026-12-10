"""Issue 84 budget estimates wrap on a separate desktop issue-list row."""
import pathlib
import re

root = pathlib.Path(__file__).resolve().parents[2]
page = (root / "chain/board/issues.html").read_text()
styles = re.search(r"<style>(.*?)</style>", page, re.S)
assert styles, "issue board has no inline styles"
base_styles = styles.group(1).split("@media", 1)[0]
assert re.search(
    r"\.row \.budget\{(?=[^}]*grid-column:2/4)(?=[^}]*display:block)"
    r"(?=[^}]*white-space:normal)(?=[^}]*overflow-wrap:anywhere)[^}]*\}",
    base_styles,
), "desktop issue estimate should wrap on a separate row"
assert '<span class="s">${meta}</span>${budget}' in page, (
    "issue estimate should be a separate issue-row line"
)
print("PASS issue budget estimate wraps in a separate desktop list row")
