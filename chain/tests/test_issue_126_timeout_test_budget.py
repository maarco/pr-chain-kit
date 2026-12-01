"""The Issue #70 descendant test must allow its child to start before timeout."""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
test_path = ROOT / "chain/tests/test_issue_70_safety.py"
tree = ast.parse(test_path.read_text())
timeouts = [
    node.value.value
    for node in ast.walk(tree)
    if isinstance(node, ast.Assign)
    and any(
        isinstance(target, ast.Attribute)
        and target.attr == "AGENT_TIMEOUT"
        for target in node.targets
    )
    and isinstance(node.value, ast.Constant)
    and isinstance(node.value.value, (int, float))
]
assert timeouts == [5.0], timeouts
