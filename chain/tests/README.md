# Tests

CI runs `test_*.py` in this directory as separate Python processes. These are mostly standalone scripts: assertions must execute when the file is run directly, including any calls in a `__main__` block. Process isolation matters because many scripts change environment variables or module globals.

Tests that need pytest fixtures cannot rely on the script loop. Add their modules to the `Pytest tests` step in `.github/workflows/ci.yml`. That step also runs `starter-pack/tests/` when the directory exists. Run the same targets locally with `python -m pytest -q chain/tests/test_project_report.py` and, if present, `python -m pytest -q starter-pack/tests`.

CI also checks for unregistered pytest-style test functions before running pytest. Add pytest-only modules to `PYTEST_MODULES` in `chain/check_test_discovery.py`; the check fails if a new module would otherwise be silently skipped. Existing dynamic standalone harnesses are listed separately in the checker.

## The MCP client test

`test_issue_744_mcp_client.py` needs the packages in `chain/gateway-requirements.txt`, which the kit never installs for itself. With a Python that lacks them, or has another version of `mcp`, the file says so and skips its tests, so the script loop alone does not prove the MCP server. Run it with an environment of its own, locally or as a step of the `tests` job (that step needs the internet, the test does not):

```bash
python -m venv "$RUNNER_TEMP/mcp"
"$RUNNER_TEMP/mcp/bin/python" -m pip install --quiet --no-deps --only-binary :all: -r chain/gateway-requirements.txt
"$RUNNER_TEMP/mcp/bin/python" -B chain/tests/test_issue_744_mcp_client.py
```
