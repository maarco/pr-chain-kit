"""Long chain reasons stay readable on the PR and Issue detail pages."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


for page_name in ("prs.html", "issues.html"):
    page = (ROOT / "chain" / "board" / page_name).read_text()
    assert "kv('Chain Note',chainNote(ch.why))" in page, f"{page_name} must render the bounded chain note"
    helper = re.search(r"function chainNote\(why\)\{(?P<body>.*?)\n\}", page, re.DOTALL)
    assert helper, f"{page_name} must include a chain note renderer"
    assert "Show full note" in helper["body"], f"{page_name} must provide an expand control"
    assert '<div class="chain-note-full">${esc(why)}</div>' in helper["body"], (
        f"{page_name} must preserve the complete escaped reason in the expanded note"
    )
    assert ".chain-note-preview" in page and "max-height" in page, f"{page_name} must constrain the preview"

print("PASS")
