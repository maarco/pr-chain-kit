"""Fail CI when a pytest-only chain test is absent from the pytest target list."""
import ast
import sys
from pathlib import Path

# These modules are intentionally run through pytest in .github/workflows/ci.yml.
PYTEST_MODULES = {
    "test_batch_active_check_timeout.py",
    "test_issue_133_agent_run_cap.py",
    "test_issue_151_unverifiable_complete_outcome.py",
    "test_issue_353_limit_status.py",
    "test_issue_353_merge_flow_client.py",
    "test_issue_379_merge_check_timeout.py",
    "test_issue_496_host_check_slots.py",
    "test_issue_778_collect_order.py",
    "test_issue_538_empty_check_names.py",
    "test_issue_380_same_named_checks.py",
    "test_issue_81_remote_home.py",
    "test_issue_81_remote_output.py",
    "test_issue_83_malformed_inflight_record.py",
    "test_issue_83_zombie_agent.py",
    "test_issue_preflight.py",
    "test_issue_preflight_entry.py",
    "test_project_report.py",
    "test_steward_board_cleanup.py",
    "test_validate_config_github.py",
}
# These existing standalone files use dynamic dispatch to run their test functions.
SCRIPT_HARNESSES = {
    "test_dependency_workflow.py",
    "test_host_plugin.py",
    "test_pr_text_snapshot.py",
    "test_review_gate_routing.py",
}


class ExecutedCalls(ast.NodeVisitor):
    """Find module-level calls, including calls inside an entry-point guard."""
    def __init__(self, functions):
        self.functions = functions
        self.names = set()
        self.visited = set()
        self.pytest_main = False
        self.unittest_main = False

    def visit_FunctionDef(self, node):
        pass

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            name = node.func.id
            self.names.add(name)
            if name in self.functions and name not in self.visited:
                self.visited.add(name)
                for statement in self.functions[name].body:
                    self.visit(statement)
        if (isinstance(node.func, ast.Attribute) and node.func.attr == "main"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest"):
            self.pytest_main = True
        if (isinstance(node.func, ast.Attribute) and node.func.attr == "main"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "unittest"):
            self.unittest_main = True
        self.generic_visit(node)


def missing_tests(source):
    tree = ast.parse(source)
    functions = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name.startswith("test_")}
    classes = {node.name for node in tree.body if isinstance(node, ast.ClassDef) and node.name.startswith("Test")}
    definitions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    calls = ExecutedCalls(definitions)
    calls.visit(tree)
    if calls.unittest_main:
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any(isinstance(base, ast.Attribute) and base.attr == "TestCase"
                    and isinstance(base.value, ast.Name) and base.value.id == "unittest" for base in node.bases):
                classes.discard(node.name)
    return set() if calls.pytest_main else (functions - calls.names) | classes


def check(directory):
    omitted = {}
    for path in sorted(directory.glob("test_*.py")):
        if path.name not in PYTEST_MODULES | SCRIPT_HARNESSES and (missing := missing_tests(path.read_text())):
            omitted[path.name] = sorted(missing)
    return omitted


if __name__ == "__main__":
    missing = check(Path(__file__).parent / "tests")
    if missing:
        for name, tests in missing.items():
            print(f"{name}: tests are not run by the script loop or pytest target list: {', '.join(tests)}", file=sys.stderr)
        raise SystemExit(1)
    for name in sorted(PYTEST_MODULES):
        print(f"chain/tests/{name}")
