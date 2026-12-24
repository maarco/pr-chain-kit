"""Chain history exposes the provider recorded for an agent run."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
page = (ROOT / "chain/board/prs.html").read_text()
assert "r.provider" in page, "chain history must show the provider actually used"
print("PASS")
