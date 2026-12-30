"""Regression coverage for CI test targets drifting away from README.md."""
import fixture_config  # noqa: F401,I001

import io
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class CiInventoryGuardTests(unittest.TestCase):
    def test_removed_ci_target_makes_the_readme_guard_fail(self):
        archive = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
        env = dict(__import__("os").environ)
        with tempfile.TemporaryDirectory(prefix="issue-573-ci-drift-") as temporary:
            fixture = Path(temporary)
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
                source.extractall(fixture)

            workflow = fixture / ".github/workflows/ci.yml"
            text = workflow.read_text(encoding="utf-8")
            self.assertIn("starter-pack/tests", text)
            workflow.write_text(text.replace("starter-pack/tests", "starter-pack/no-tests"), encoding="utf-8")
            subprocess.run(["git", "init", "--quiet"], cwd=fixture, env=env, check=True)
            subprocess.run(["git", "add", "-A"], cwd=fixture, env=env, check=True)

            result = subprocess.run(
                [sys.executable, "-B", "chain/tests/test_issue_573_readme_claims.py",
                 "ReadmeClaims.test_readme_test_inventory_covers_ci_targets"],
                cwd=fixture, env=env, text=True, capture_output=True, check=False,
            )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_linux_sandbox_claim_makes_readme_guard_fail(self):
        archive = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
        old_claim = """- Reviewers run in a read-only sandbox by default: `sandbox-exec` on macOS, bubblewrap (`bwrap`) on Linux.
  `[agent] require_sandbox = false` lets them run without one; the chain then relies on a post-run clean-worktree check,
  which does not prevent writes. Optional Linux sandbox profiles are described in the config template.
"""
        env = dict(__import__("os").environ)
        with tempfile.TemporaryDirectory(prefix="issue-573-sandbox-drift-") as temporary:
            fixture = Path(temporary)
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
                source.extractall(fixture)

            readme = fixture / "README.md"
            text, count = re.subn(r"^- With `host`.*?(?=^- Set `\[ui\])", old_claim,
                                  readme.read_text(encoding="utf-8"), count=1, flags=re.MULTILINE | re.DOTALL)
            self.assertEqual(count, 1)
            readme.write_text(text, encoding="utf-8")
            subprocess.run(["git", "init", "--quiet"], cwd=fixture, env=env, check=True)
            subprocess.run(["git", "add", "-A"], cwd=fixture, env=env, check=True)

            result = subprocess.run(
                [sys.executable, "-B", "chain/tests/test_issue_573_readme_claims.py",
                 "ReadmeClaims.test_every_sandbox_of_a_reviewer_is_named"],
                cwd=fixture, env=env, text=True, capture_output=True, check=False,
            )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
