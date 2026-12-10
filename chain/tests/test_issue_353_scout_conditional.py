"""The scout's all-state duplicate check must use the conditional shared GitHub client."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TREE = ast.parse((ROOT / "bin" / "pr-chain").read_text())
SCOUT = next(node for node in TREE.body if isinstance(node, ast.FunctionDef) and node.name == "scout")
CALLS = [node for node in ast.walk(SCOUT) if isinstance(node, ast.Call)]

assert any(
    isinstance(node.func, ast.Attribute)
    and node.func.attr == "issues"
    and isinstance(node.func.value, ast.Call)
    and isinstance(node.func.value.func, ast.Name)
    and node.func.value.func.id == "gh_client"
    for node in CALLS
), "scout must read all-state issues through the conditional client"
assert not any(
    isinstance(node.func, ast.Name)
    and node.func.id == "gh_json"
    and any(isinstance(arg, ast.Constant) and arg.value == "issue" for arg in node.args)
    for node in CALLS
), "scout must not start an unconditional gh issue list"
print("ok scout uses the conditional issue client")
