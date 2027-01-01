"""Keep blocker categories, reasons, and the current-head boundary visible in the board templates."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
page = (root / "chain/board/prs.html").read_text()

# The Needs Human set includes the policy hold and the chain's other attention states.
assert "POLICY-HOLD" in page[page.index("const attention="):page.index("function listHtml")]
assert "Policy Hold" in page[page.index("const blockerLabel="):page.index("function listHtml")]
# List rows show a category and escaped reason only for open PRs, marking an older result.
list_template = page[page.index("function listHtml"):page.index("async function loadList")]
assert "p.state==='OPEN'&&attention.test(p.chain||'')" in list_template
assert "'STOPPED-OTHER':'Stopped'" in page
assert "blockerLabel(p.chain==='STOPPED'" in list_template
assert "esc(gateReason(p))" in list_template
assert "p.chain_head!==p.head?' (Earlier Head)'" in list_template
# Detail panels keep closed PRs out, label stale heads, escape reasons, and provide an empty-reason fallback.
attn = page[page.index("function attn(d)"):page.index("function kv(")]
assert "d.state!=='OPEN'||!attention.test(ch.status||'')" in attn
assert "Earlier Head" in attn and "esc(why.trim())" in attn
assert "No reason recorded." in attn
assert "ch.status==='POLICY-HOLD'" in attn
assert "ch.status==='STOPPED'&&why.startsWith('STOP file')" in attn
print("PASS: blocker list and detail rendering contract")
