"""Steward configuration and scheduler eligibility stay bounded."""

import importlib
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHAIN = str(ROOT / "chain")
if CHAIN not in sys.path:
    sys.path.insert(0, CHAIN)

config = importlib.import_module("config")
steward = importlib.import_module("steward")


def load_config(steward_settings=None):
    cfg = config.Cfg()
    data = {"repo": {"slug": "sample/repo"}}
    if steward_settings is not None:
        data["steward"] = steward_settings
    cfg.load(data, env={}, near=ROOT, fallback=ROOT)
    return cfg


class StewardSchedulingTest(unittest.TestCase):
    def test_defaults_and_per_job_modes_are_exposed(self):
        settings = load_config().steward
        self.assertEqual(settings["interval_hours"], 2)
        self.assertEqual(
            settings["jobs"],
            {"type_labels": "report", "unreproduced": "report", "stuck": "report"},
        )
        self.assertEqual(settings["labels"]["types"], {
            "fix": "bug", "feat": "enhancement", "docs": "documentation"
        })
        self.assertEqual(settings["labels"]["hold"], "steward-hold")
        self.assertEqual(settings["max_writes_per_pass"], 10)
        self.assertEqual(settings["max_model_calls_per_pass"], 3)
        self.assertEqual(settings["max_model_calls_per_day"], 12)
        self.assertEqual(settings["extra_retries"], 1)
        self.assertEqual(settings["extra_rounds"], 2)

        configured = load_config({"jobs": {"type_labels": "act", "stuck": "off"}}).steward
        self.assertEqual(configured["jobs"], {
            "type_labels": "act", "unreproduced": "report", "stuck": "off"
        })

    def test_interval_hours_must_be_finite_and_positive(self):
        for interval in (float("nan"), float("inf"), float("-inf"), 0, -1, 10**400):
            with self.subTest(interval=interval), self.assertRaisesRegex(
                SystemExit, "finite positive number"
            ):
                load_config({"interval_hours": interval})

    def test_invalid_job_mode_is_rejected(self):
        with self.assertRaisesRegex(SystemExit, "off, report, or act"):
            load_config({"jobs": {"type_labels": "always"}})

    def test_scheduler_requires_due_interval_free_slot_no_wait_and_no_pause(self):
        eligible = {"interval_elapsed": True, "slot_free": True,
                    "chain_waiting": False, "rate_paused": False}
        self.assertTrue(steward.can_schedule(**eligible))
        for condition, value in (
            ("interval_elapsed", False),
            ("slot_free", False),
            ("chain_waiting", True),
            ("rate_paused", True),
        ):
            with self.subTest(condition=condition):
                blocked = {**eligible, condition: value}
                self.assertFalse(steward.can_schedule(**blocked))

    def test_interval_uses_latest_steward_row_and_skips_torn_lines(self):
        now = datetime(2026, 12, 18, 12, tzinfo=UTC).timestamp()
        recent = datetime.fromtimestamp(now - 60, UTC).isoformat()
        old = datetime.fromtimestamp(now - 3 * 3600, UTC).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.assertTrue(steward.is_due(work, 2, now=now))
            rows = [
                {"stage": "steward", "ts": recent},
                {"stage": "agent", "ts": datetime.fromtimestamp(now, UTC).isoformat()},
                {"stage": "steward", "ts": old},
            ]
            (work / "ledger.jsonl").write_text(
                "{broken\n" + "".join(json.dumps(row) + "\n" for row in rows),
                encoding="utf-8",
            )
            self.assertFalse(steward.is_due(work, 2, now=now))
            self.assertTrue(steward.is_due(work, 2, now=now + 2 * 3600))


if __name__ == "__main__":
    unittest.main()
