"""Ensure the PR workflow reports the stable branch-protection check."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
workflow = (root / ".github/workflows/ci.yml").read_text()
required_gate = """  ci-tests:
    name: ci/tests
    if: ${{ always() }}
    needs: [tests, recovery, package]
"""
assert required_gate in workflow, (
    "CI must publish the required ci/tests check after tests, recovery and package finish"
)
assert '          test "$TESTS_RESULT" = success' in workflow
assert '          test "$RECOVERY_RESULT" = success' in workflow
assert '          test "$PACKAGE_RESULT" = success' in workflow
print("CI required check: ok")
