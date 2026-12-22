"""Keep the fixer prompt aligned with the repeated-findings flow route."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROMPT = (ROOT / "chain/prompts/fix.md").read_text()
FLOW = json.loads((ROOT / "chain/flow.json").read_text())

assert FLOW["nodes"]["same_findings"]["next"]["same"] == "RESTING"

instruction = next(line for line in PROMPT.splitlines() if "twice the same" in line)
assert (
    "RESTING" in instruction
    and "automatic" in instruction.lower()
    and "retry" in instruction.lower()
), f"repeated findings should describe the automatic RESTING retry, got: {instruction}"
assert "person" not in instruction.lower(), instruction
