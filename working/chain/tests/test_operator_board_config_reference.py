"""The operator configuration table documents the board Host allowlist."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
text = (root / "docs/OPERATOR.md").read_text()
reference = text.split("## Configuration reference", 1)[1].split("\n## ", 1)[0]
row = next((line for line in reference.splitlines() if "`allowed_hosts`" in line), "")
assert "`[board]`" in row and "`[]`" in row and "Host" in row, (
    "board allowed_hosts needs its default and meaning in the configuration reference"
)
print("board configuration reference: PASS")
