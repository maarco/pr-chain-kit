# Tests

CI runs `test_*.py` in this directory as separate Python processes. These are mostly standalone scripts: assertions must execute when the file is run directly, including any calls in a `__main__` block. Process isolation matters because many scripts change environment variables or module globals.

Tests that need pytest fixtures cannot rely on the script loop. List their modules in `PYTEST_MODULES` in `chain/check_test_discovery.py`; CI runs that list and `starter-pack/tests/` under pytest. Run the same targets locally with `python -m pytest -q chain/tests/test_project_report.py` and, if present, `python -m pytest -q starter-pack/tests`.

`chain/check_test_discovery.py` fails CI when a module defines pytest-style tests that neither loop would run. Existing dynamic standalone harnesses are listed separately in the checker.
