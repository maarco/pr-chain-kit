"""Fixture configurations keep their work folder inside their private temporary directory."""
import json
import tempfile
import unittest
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]


class FixtureConfigPrivateWork(unittest.TestCase):
    def test_default_work_is_private_and_test_settings_is_not_home_based(self):
        defaults = json.loads((ROOT / "chain/tests/test-settings.json").read_text(encoding="utf-8"))
        self.assertFalse(defaults["paths"]["work"].startswith("~/"))

        manifest = Path(fixture_config.make())
        settings = json.loads((manifest.parent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(settings["paths"]["work"]), manifest.parent.parent / "work")

        from_settings_manifest = Path(fixture_config.make(defaults))
        from_settings = json.loads((from_settings_manifest.parent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(from_settings["paths"]["work"]), from_settings_manifest.parent.parent / "work")

        with tempfile.TemporaryDirectory() as tmp:
            custom_work = Path(tmp) / "work"
            custom = json.loads(json.dumps(defaults))
            custom["paths"]["work"] = str(custom_work)
            custom_manifest = Path(fixture_config.make(custom))
            custom_settings = json.loads((custom_manifest.parent / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(Path(custom_settings["paths"]["work"]), custom_work)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
