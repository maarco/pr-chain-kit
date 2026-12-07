"""The kollab field guide tells the agent to rewrite the web UI control inventory after a .tsx change (#260)."""
from pathlib import Path

guide = Path(__file__).resolve().parents[2] / "examples/kollab/field-guide-project.md"
webui_row = next(line for line in guide.read_text().splitlines() if line.startswith("| ci/tests (webui) |"))

assert "npm run inventory:workflow" in webui_row, "the ci/tests (webui) row must name the inventory command"
assert "tests/webui-workflow-inventory.json" in webui_row, "the row must name the file the command rewrites"
assert ".tsx" in webui_row, "the row must say when to run it: after a control changes in a .tsx file"
assert "adding, moving or removing a control" in webui_row, "the row must name the control changes that require an inventory rewrite"
assert "read `git diff tests/webui-workflow-inventory.json`" in webui_row, "the row must tell the agent to review the rewritten inventory"
assert "commit that file with the change" in webui_row, "the row must tell the agent to commit the rewritten inventory"
print("test_issue_260_kollab_inventory_command: PASS")
