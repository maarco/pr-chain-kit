"""The kollab field guide tells the agent to rewrite the web UI control inventory after a .tsx change (#260)."""
from pathlib import Path

guide = Path(__file__).resolve().parents[2] / "examples/kollab/field-guide-project.md"
webui_row = next(line for line in guide.read_text().splitlines() if line.startswith("| ci/tests (webui) |"))

assert "npm run inventory:workflow" in webui_row, "the ci/tests (webui) row must name the inventory command"
assert "tests/webui-workflow-inventory.json" in webui_row, "the row must name the file the command rewrites"
assert ".tsx" in webui_row, "the row must say when to run it: after a control changes in a .tsx file"
print("test_issue_260_kollab_inventory_command: PASS")
