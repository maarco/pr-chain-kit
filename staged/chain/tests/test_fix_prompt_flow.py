"""Keep the fixer prompt aligned with the repeated-findings flow route."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FLOW_PATHS = (
    ROOT / "chain/flow.json",
    ROOT / "docs/specs/github-coordination/existing/flow.json",
    ROOT / "docs/specs/github-coordination/proposed/workflow.json",
)
PROMPT_PATHS = (
    ROOT / "chain/prompts/fix.md",
    ROOT / "docs/specs/github-coordination/existing/prompts/fix.md",
    ROOT / "docs/specs/github-coordination/proposed/prompts/fix.md",
)

for flow_path in FLOW_PATHS:
    flow = json.loads(flow_path.read_text())
    assert flow["nodes"]["same_findings"]["next"]["same"] == "RESTING"
    assert "back after" in flow["end_states"]["RESTING"]["then"]

for prompt_path in PROMPT_PATHS:
    prompt = prompt_path.read_text()
    instruction = next(line for line in prompt.splitlines() if "twice the same" in line)
    assert (
        "RESTING" in instruction
        and "automatic" in instruction.lower()
        and "retry" in instruction.lower()
    ), f"repeated findings should describe the automatic RESTING retry, got: {instruction}"
    assert "person" not in instruction.lower(), instruction
