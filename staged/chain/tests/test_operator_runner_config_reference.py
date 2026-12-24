"""The operator configuration reference covers stage runner settings."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
text = (root / "docs/OPERATOR.md").read_text()
reference = text.split("## Configuration reference", 1)[1].split("\n## ", 1)[0]
required = ("[runner]", "`type`", "`image`", "`size`", "`tools`", "`network`", "`runtime`", "`hosts`", "`per_host_limit`")
missing = [item for item in required if item not in reference]
if missing:
    print(f"FAIL runner settings missing from configuration reference: {missing}")
    raise SystemExit(1)
print("runner configuration reference: PASS")
