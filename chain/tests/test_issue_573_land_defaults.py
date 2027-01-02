"""Regression coverage for every documented [land] default."""
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class LandDefaultsDriftTests(unittest.TestCase):
    def test_stale_merge_bot_wait_default_makes_readme_guard_fail(self):
        archive = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
        env = dict(os.environ)
        with tempfile.TemporaryDirectory(prefix="issue-573-land-default-") as temporary:
            fixture = Path(temporary)
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
                source.extractall(fixture)

            readme = fixture / "README.md"
            text = readme.read_text(encoding="utf-8")
            old_default = "| `merge_bot_wait_seconds` | `0` |"
            self.assertIn(old_default, text)
            readme.write_text(text.replace(old_default, "| `merge_bot_wait_seconds` | `900` |", 1), encoding="utf-8")
            subprocess.run(["git", "init", "--quiet"], cwd=fixture, env=env, check=True)
            subprocess.run(["git", "add", "-A"], cwd=fixture, env=env, check=True)

            result = subprocess.run(
                [sys.executable, "-B", "chain/tests/test_issue_573_readme_claims.py",
                 "ReadmeClaims.test_the_merge_defaults_are_the_ones_of_the_code"],
                cwd=fixture, env=env, text=True, capture_output=True, check=False,
            )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("900", result.stdout + result.stderr)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
