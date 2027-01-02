"""Exercise the same config check used in CI against a broken manifest."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from template_config import copy_template

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs/specs/github-coordination/proposed"
CHECK = ROOT / "bin/pr-chain-check-config"


class ConfigurationCompatibilityTest(unittest.TestCase):
    def test_prompt_and_workflow_must_match_the_kit(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            copy_template(config)

            def check():
                return subprocess.run(
                    [sys.executable, str(CHECK), str(config / "config.example.json")],
                    text=True, capture_output=True, check=False,
                )

            self.assertEqual(check().returncode, 0)
            path = config / "prompts.json"
            prompts = json.loads(path.read_text())
            del prompts["templates"]["issue-preflight"]
            path.write_text(json.dumps(prompts))
            result = check()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("issue-preflight", result.stderr)

            shutil.copyfile(TEMPLATE / "prompts.json", path)
            path = config / "workflow.json"
            for route in ("closed", "wait_pr", "build_error"):
                with self.subTest(route=route):
                    workflow = json.loads((TEMPLATE / "workflow.json").read_text())
                    del workflow["nodes"]["shared_build"]["next"][route]
                    path.write_text(json.dumps(workflow))
                    result = check()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(route, result.stderr)

            workflow = json.loads((TEMPLATE / "workflow.json").read_text())
            workflow["end_states"]["BUILD-ERROR"]["group"] = "stopped"
            path.write_text(json.dumps(workflow))
            result = check()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BUILD-ERROR", result.stderr)


if __name__ == "__main__":
    unittest.main()
