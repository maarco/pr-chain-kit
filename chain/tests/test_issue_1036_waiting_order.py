"""#1036: among open pull requests of one priority, the one that has waited longest for an agent comes first."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue1036_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = importlib.import_module("shared_steps")

ORDER = ["priority/p0", "priority/p1"]


class WaitingOrder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="pr-chain-1036-")
        self.addCleanup(folder.cleanup)
        self.ledger = Path(folder.name) / "ledger.jsonl"
        change = patch.object(pc, "LEDGER", self.ledger)
        change.start()
        self.addCleanup(change.stop)

    def record(self, *rows):
        self.ledger.write_text("".join((row if isinstance(row, str) else json.dumps(row)) + "\n" for row in rows), encoding="utf-8")

    def order(self, *rows):
        prs = [{"number": n, "labels": [label], "mergeStateStatus": merge} for n, label, merge in rows]
        shared_steps._rank_open_prs(SimpleNamespace(pc=pc), prs, [], ORDER)
        return [pr["number"] for pr in prs]

    def test_one_that_never_had_an_agent_comes_before_an_older_one_that_had(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-02T03:00:00"})
        self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [9, 3])

    def test_the_longest_wait_since_the_last_agent_comes_first(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-01T01:00:00"},
                    {"pr": 9, "stage": "agent", "ts": "2026-01-01T23:00:00"},
                    {"pr": 3, "stage": "agent", "ts": "2026-01-02T03:00:00"})
        self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [9, 3])

    def test_latest_agent_row_wins_when_the_clock_moves_back(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-01T10:00:00+0000"},
                    {"pr": 3, "stage": "agent", "ts": "2026-01-01T09:00:00+0000"},
                    {"pr": 9, "stage": "agent", "ts": "2026-01-01T09:30:00+0000"})
        self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [3, 9])

    def test_parseable_noncanonical_agent_timestamp_orders_by_time(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-01T10:00:00+0000"},
                    {"pr": 9, "stage": "agent", "ts": "2026-1-1T2:00:00+0000"})
        self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [9, 3])

    def test_legacy_timestamps_from_different_timezones_use_ledger_order(self):
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "UTC"
            time.tzset()
            # PR 3 ran at 12:00 UTC; PR 9 ran later at 10:00 UTC-05:00.
            self.record({"pr": 3, "stage": "agent", "ts": "2026-01-01T12:00:00"},
                        {"pr": 9, "stage": "agent", "ts": "2026-01-01T10:00:00"})
            self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [3, 9])
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    def test_fall_back_order_and_new_agent_timestamps_keep_absolute_time(self):
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "America/New_York"
            time.tzset()
            self.record({"pr": 3, "stage": "agent", "ts": "2026-11-01T01:50:00"},
                        {"pr": 9, "stage": "agent", "ts": "2026-11-01T01:10:00"})
            self.assertEqual(self.order((9, "priority/p1", "BEHIND"), (3, "priority/p1", "BEHIND")), [3, 9])
            self.record({"pr": 3, "stage": "agent", "ts": "2026-11-01T01:10:00-0500"},
                        {"pr": 9, "stage": "agent", "ts": "2026-11-01T01:50:00-0400"})
            self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [9, 3])
            pc.ledger(stage="agent", pr=15)
            logged = json.loads(self.ledger.read_text(encoding="utf-8").splitlines()[-1])
            self.assertRegex(logged["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4}$")
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    def test_equal_wall_times_in_fall_back_hour_follow_ledger_order(self):
        previous_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "America/New_York"
            time.tzset()
            self.record({"pr": 9, "stage": "agent", "ts": "2026-11-01T01:10:00"},
                        {"pr": 3, "stage": "agent", "ts": "2026-11-01T01:10:00"})
            self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [9, 3])
        finally:
            if previous_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous_tz
            time.tzset()

    def test_only_an_agent_counts_as_a_turn(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-01T01:00:00"},
                    {"pr": 9, "stage": "agent", "ts": "2026-01-01T02:00:00"},
                    {"pr": 3, "stage": "shared-end", "ts": "2026-01-02T03:00:00"})  # a look at its checks
        self.assertEqual(self.order((9, "priority/p1", "BEHIND"), (3, "priority/p1", "BEHIND")), [3, 9])

    def test_priority_and_conflicts_still_decide_before_the_wait(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-02T03:00:00"})
        self.assertEqual(self.order((9, "priority/p1", "BEHIND"), (3, "priority/p0", "BEHIND")), [3, 9])
        self.assertEqual(self.order((9, "priority/p1", "DIRTY"), (3, "priority/p1", "BEHIND")), [3, 9])

    def test_without_a_readable_record_the_number_decides(self):
        rows = [(n, "priority/p1", "BEHIND") for n in (9, 5, 3)]
        self.assertEqual(self.order(*rows), [3, 5, 9])
        self.record("{", "[]", {"pr": 5, "stage": "agent"}, {"stage": "agent", "issue": 7, "ts": "2026-01-01T01:00:00"})
        self.assertEqual(self.order(*rows), [3, 5, 9])

    def test_invalid_utf8_ledger_uses_numeric_fallback(self):
        self.ledger.write_bytes(b"\xff")
        self.assertEqual(self.order((9, "priority/p1", "BEHIND"), (3, "priority/p1", "BEHIND")), [3, 9])

    def test_invalid_agent_timestamp_uses_numeric_fallback(self):
        self.record({"pr": 3, "stage": "agent", "ts": "not-a-time"},
                    {"pr": 9, "stage": "agent", "ts": "2026-01-01T01:00:00"})
        self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [3, 9])

    def test_invalid_timestamp_does_not_make_a_served_pr_look_unserved(self):
        self.record({"pr": 3, "stage": "agent", "ts": "2026-01-01T01:00:00"},
                    {"pr": 9, "stage": "agent", "ts": "not-a-time"})
        self.assertEqual(self.order((3, "priority/p1", "BEHIND"), (9, "priority/p1", "BEHIND")), [3, 9])

    def test_malformed_pr_key_uses_numeric_fallback(self):
        self.record({"pr": [1], "stage": "agent", "ts": "2026-01-01T00:00:00"})
        self.assertEqual(self.order((9, "priority/p1", "BEHIND"), (3, "priority/p1", "BEHIND")), [3, 9])


if __name__ == "__main__":
    unittest.main()
