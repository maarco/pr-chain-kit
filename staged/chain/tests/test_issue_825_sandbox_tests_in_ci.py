"""Every test file that needs Bubblewrap runs in the one CI job that has it; elsewhere its tests are skipped (#825)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEEDS_SANDBOX = re.compile(
    r"""(?:^[ \t]*@unittest\.skipUnless\(.*which\("bwrap"\)|^[ \t]*if bwrap_probe_available:)""",
    re.MULTILINE,
)


class SandboxTestsInCI(unittest.TestCase):
    def test_the_job_with_the_sandbox_runs_every_file_that_needs_it(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job = re.search(r"\n  recovery:\n(.*?)\n  \w[\w-]*:\n", workflow, re.DOTALL).group(1)
        self.assertIn("bubblewrap", job)
        needs = [path.stem for path in sorted((ROOT / "chain/tests").glob("test_*.py"))
                 if path != Path(__file__).resolve() and NEEDS_SANDBOX.search(path.read_text())]
        self.assertIn("test_shared_cli_build", needs)
        self.assertIn("test_sandbox_profiles", needs)
        self.assertEqual([name for name in needs if not re.search(rf"\b{name}\b", job)], [])


if __name__ == "__main__":
    unittest.main()
