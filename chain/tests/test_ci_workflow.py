"""The chain's required CI context must finish after every workflow run."""

import re
from pathlib import Path


workflow = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
text = workflow.read_text()
match = re.search(r"(?ms)^  ci-tests:\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)", text)
assert match, "workflow has no stable ci/tests check"

job = match.group(1)
assert re.search(r"(?m)^    name: ci/tests$", job), "stable check name is missing"
assert re.search(r"(?m)^    if: \$\{\{ always\(\) \}\}$", job), "check must run after failures"
assert re.search(r"(?m)^    needs: \[tests, package\]$", job), "check must wait for all CI jobs"
assert "${{ needs.tests.result }}" in job, "test result is not gated"
assert "${{ needs.package.result }}" in job, "package result is not gated"
assert 'test "$TESTS_RESULT" = success' in job, "test failures must fail the check"
assert 'test "$PACKAGE_RESULT" = success' in job, "package failures must fail the check"
print("ci workflow required context: clean")
