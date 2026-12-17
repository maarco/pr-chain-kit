"""validate-config rejects malformed settings before normal startup reaches them."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROPOSED = ROOT / "docs" / "specs" / "github-coordination" / "proposed"
CLI = "from pr_chain_kit.cli import main; main()"


class ValidateConfigSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="validate-config-settings-")
        self.addCleanup(self.temp.cleanup)
        self.config_dir = Path(self.temp.name) / "config"
        shutil.copytree(PROPOSED, self.config_dir)
        self.manifest = self.config_dir / "config.example.json"
        self.settings_path = self.config_dir / "settings.json"
        settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        settings["runner"] = "broken"
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")

    def test_rejects_non_table_runner_with_settings_error(self):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))}
        result = subprocess.run(
            [sys.executable, "-B", "-c", CLI, "validate-config", str(self.manifest)],
            cwd=ROOT, env=env, text=True, capture_output=True, timeout=30, check=False,
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("settings [runner] must be a table", result.stderr)
        self.assertNotIn("Valid shared configuration:", result.stdout)


if __name__ == "__main__":
    unittest.main()
