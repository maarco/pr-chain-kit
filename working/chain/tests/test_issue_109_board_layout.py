"""Board page layout (issue 109): the graph is as tall as its rows, side lanes sit below the stage labels,
rows wrap only when they have to, and nothing is marked with a one-sided border."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
page = (root / "bin" / "pr-chain-board").read_text(encoding="utf-8")
wiki = (root / "chain" / "board" / "wiki.html").read_text(encoding="utf-8")
repo_js = (root / "chain" / "board" / "repo.js").read_text(encoding="utf-8")


def has(text, why):
    assert text in page, why


def rule(source, selector):
    return source.split(selector + "{", 1)[1].split("}", 1)[0]


has("height:min(var(--sh,var(--auto,260px)),60vh)", "the graph height must come from its content unless dragged")
assert "#stage:not(.flat){min-height" not in page, "a forced graph height leaves empty space above and below"
has("setProperty('--auto'", "fit() must size the graph to its rows")
has("first=s=>Math.max(1.9,.99+(lab+6)/s)", "side lanes must start below the stage labels")
has("measureText(txt)", "lane labels must be sized to their text")
has("grid-template-columns:46px minmax(0,1fr) fit-content(60%) 28px", "row status must stay on one line when it fits")
has("#queue td.d{white-space:nowrap}", "up-next counts must not break inside a cell")
has(".lr .t{color:var(--mid);overflow-wrap:anywhere}", "row titles must wrap")
for selector in (".lr .t", ".lr .s", ".why"):
    body = rule(page, selector)
    assert "ellipsis" not in body and "line-clamp" not in body, f"{selector} must show all of its text"
has("@media(max-width:700px){.lst{max-height:none}}", "phone lists must show whole rows")
assert "border-left" not in rule(page, ".e.say") + rule(page, ".e.say.last"), "feed messages must not carry a side stripe"
assert "box-shadow:inset" not in rule(wiki, ".node.on"), "the current wiki step must not carry a side stripe"
assert "border-top" not in wiki, "wiki tables separate rows without lines"
assert ".top .brand{flex-wrap:wrap" in repo_js, "the board tabs must wrap instead of being cut off"
assert "bar.className = 'bar'" in repo_js, "phone titles hide the separator bars"
print("ok  board layout (issue 109)")
