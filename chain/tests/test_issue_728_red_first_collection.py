"""#728: place-log tests must collect without importing PR-only code eagerly."""

import ast
from pathlib import Path

import pytest


def test_place_log_concurrency_suite_has_no_eager_logger_import():
    path = Path(__file__).with_name("test_issue_728_place_log_concurrency.py")
    tree = ast.parse(path.read_text())
    imports = []
    for node in tree.body:
        if (
            isinstance(node, ast.Import) and any(alias.name == "place_log" for alias in node.names)
        ) or (isinstance(node, ast.ImportFrom) and node.module == "place_log"):
            imports.append(node.lineno)
    assert not imports, f"place_log imported at module scope on line(s) {imports}"


def test_place_log_recovery_suite_has_no_eager_logger_import():
    path = Path(__file__).with_name("test_issue_728_place_log_recovery.py")
    tree = ast.parse(path.read_text())
    imports = []
    for node in tree.body:
        if (
            isinstance(node, ast.Import) and any(alias.name == "place_log" for alias in node.names)
        ) or (isinstance(node, ast.ImportFrom) and node.module == "place_log"):
            imports.append(node.lineno)
    assert not imports, f"place_log imported at module scope on line(s) {imports}"


def test_closed_wait_recovery_case_does_not_import_pr_only_logger():
    path = Path(__file__).with_name("test_issue_728_place_log.py")
    tree = ast.parse(path.read_text())
    test = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "test_b_closed_wait_uses_log_after_place_state_write_failed"
    )
    imports = [
        node.lineno
        for node in ast.walk(test)
        if (
            isinstance(node, ast.Import)
            and any(alias.name == "place_log" for alias in node.names)
        )
        or (isinstance(node, ast.ImportFrom) and node.module == "place_log")
    ]
    assert not imports, f"closed-wait recovery imports place_log at line(s) {imports}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
