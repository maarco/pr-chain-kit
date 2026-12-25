"""A manually dispatched nightly release must run only from main."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/nightly.yml"
assert "if: github.ref == 'refs/heads/main'" in WORKFLOW.read_text(), (
    "the nightly release plan job must skip manual dispatches from non-main branches"
)
print("nightly release dispatch is restricted to main")
