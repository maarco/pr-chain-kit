# Tests

CI runs `test_*.py` in this directory as separate Python processes. These are mostly standalone scripts: assertions must execute when the file is run directly, including any calls in a `__main__` block. Process isolation matters because many scripts change environment variables or module globals.

Tests that need pytest fixtures cannot rely on the script loop. Add their modules to the `Pytest tests` step in `.github/workflows/ci.yml`. That step also runs `starter-pack/tests/` when the directory exists. Run the same targets locally with `python -m pytest -q chain/tests/test_project_report.py` and, if present, `python -m pytest -q starter-pack/tests`.

CI also checks for unregistered pytest-style test functions before running pytest. Add pytest-only modules to `PYTEST_MODULES` in `chain/check_test_discovery.py`; the check fails if a new module would otherwise be silently skipped. Existing dynamic standalone harnesses are listed separately in the checker.
