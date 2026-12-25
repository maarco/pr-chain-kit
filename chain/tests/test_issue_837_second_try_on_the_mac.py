"""On the self-hosted Mac a failed test file gets a second try, alone. A real fault still fails (#837)."""
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PASSES = "print('fine')\n"
FAILS = "raise SystemExit('broken')\n"
# Fails while the other tests run beside it, passes afterwards.
FAILS_ONCE = """from pathlib import Path
seen = Path(__file__).with_suffix(".seen")
if not seen.exists():
    seen.touch()
    raise SystemExit("ran out of time")
"""


class SecondTry(unittest.TestCase):
    def step(self, self_hosted, **files):
        """Run the workflow's Tests step on these files and return its result."""
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        block = re.search(r"\n      - name: Tests\n.*?\n        run: \|\n(.*?)\n      (?=- name|#)", workflow, re.DOTALL).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            tests, tools = Path(tmp) / "chain/tests", Path(tmp) / "bin"
            tests.mkdir(parents=True)
            tools.mkdir()
            (tools / "python").symlink_to(sys.executable)
            for name, text in files.items():
                (tests / f"test_{name}.py").write_text(text)
            return subprocess.run(["bash", "-e", "-c", textwrap.dedent(block)], cwd=tmp, check=False, capture_output=True, text=True,
                                  env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "RUNNER_TEMP": tmp, "SELF_HOSTED": self_hosted})

    def test_a_test_that_passes_alone_counts_and_leaves_a_warning(self):
        r = self.step("true", a=PASSES, b=FAILS_ONCE)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("::warning file=chain/tests/test_b.py::", r.stdout)
        self.assertIn("ran out of time", r.stdout)
        self.assertNotIn("FAIL ", r.stdout)

    def test_a_real_fault_fails_both_times(self):
        r = self.step("true", a=FAILS, b=FAILS_ONCE)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL chain/tests/test_a.py", r.stdout)
        self.assertNotIn("FAIL chain/tests/test_b.py", r.stdout)

    def test_no_second_try_on_a_hosted_runner(self):
        r = self.step("false", a=FAILS_ONCE)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL chain/tests/test_a.py", r.stdout)

    def test_many_failures_are_no_accident(self):
        r = self.step("true", **{f"n{i}": FAILS_ONCE for i in range(6)})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("FAIL chain/tests/"), 6)


if __name__ == "__main__":
    unittest.main()
