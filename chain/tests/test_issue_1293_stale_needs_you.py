"""#1293: unverified saved gates are not presented as waiting for approval."""

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader(
    "issue1293_doctor_report", str(ROOT / "chain/doctor_report.py")
)
doctor_report = importlib.util.module_from_spec(
    importlib.util.spec_from_loader(loader.name, loader)
)
loader.exec_module(doctor_report)


class StaleNeedsYou(unittest.TestCase):
    def test_unverified_open_pr_list_hides_saved_human_gates_without_losing_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            saved = {
                "ts": "recent",
                "rows": [
                    {
                        "pr": 3456,
                        "kind": "needs-you",
                        "what": "AWAIT-HUMAN: UI PR passed, screenshots posted",
                        "action": "none",
                    },
                    {"kind": "workflow-differs", "what": "workflow differs", "action": "none"},
                ],
            }
            report.write_text(json.dumps(saved))
            fresh = time.time() - 60
            os.utime(report, (fresh, fresh))

            cases = ("unavailable", "refreshing", "stale", "failed", "partial", "unknown")
            for status in cases:
                with self.subTest(status=status):
                    result = doctor_report.board_snapshot(
                        work, open_prs=None, open_prs_status=status
                    )

                    self.assertFalse(
                        any(row.get("kind") == "needs-you" for row in result["rows"])
                    )
                    unverified = next(
                        row for row in result["rows"]
                        if row.get("kind") == "diagnostics-unverified"
                    )
                    self.assertIn("unverified", unverified["what"])
                    self.assertEqual(json.loads(report.read_text()), saved)
                    self.assertIn(
                        "workflow-differs",
                        [row.get("kind") for row in result["rows"]],
                    )

    def test_stale_diagnostic_snapshot_still_marks_open_pr_list_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            saved = {
                "ts": "old",
                "rows": [
                    {
                        "pr": 3456,
                        "kind": "needs-you",
                        "what": "AWAIT-HUMAN: UI PR passed, screenshots posted",
                        "action": "none",
                    }
                ],
            }
            report.write_text(json.dumps(saved))
            now = time.time()
            old = now - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (old, old))

            result = doctor_report.board_snapshot(
                work, now=now, open_prs=None, open_prs_status="failed"
            )

            kinds = [row.get("kind") for row in result["rows"]]
            self.assertNotIn("needs-you", kinds)
            self.assertIn("diagnostics-stale", kinds)
            self.assertIn("diagnostics-unverified", kinds)
            self.assertEqual(json.loads(report.read_text()), saved)


if __name__ == "__main__":
    unittest.main()
