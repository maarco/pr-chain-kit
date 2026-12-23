"""Spend displays API and connection failures."""
import pathlib

root = pathlib.Path(__file__).resolve().parents[2]
page = (root / "chain/board/spend.html").read_text()
assert "if(r.error){showError(r.error);return}" in page, "Spend hides the returned load error"
assert "catch(e){showError('Board server not answering')}" in page, "Spend hides connection failures"
print("PASS Spend shows API and connection failures")
