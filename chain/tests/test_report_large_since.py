#!/usr/bin/env python3
"""Large lookbacks should behave like unbounded reports in every output mode."""
import io
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import report  # noqa: E402

with tempfile.TemporaryDirectory() as directory:
    work = pathlib.Path(directory)
    (work / "ledger.jsonl").write_text(json.dumps({
        "pr": 1, "stage": "end", "status": "MERGED", "ts": "2000-01-01T00:00:00",
    }) + "\n")
    for export in (None, "csv", "markdown"):
        for use_git in (False, True):
            expected = io.StringIO()
            actual = io.StringIO()
            options = {"export": export, "use_git": use_git, "checkout": work}
            assert report.run(work, out=expected, **options) == 0
            assert report.run(work, since_days=10**400, out=actual, **options) == 0
            assert actual.getvalue() == expected.getvalue(), (export, use_git)
    for days in (10**8, 10**20):
        actual = io.StringIO()
        expected = io.StringIO()
        assert report.run(work, use_git=True, checkout=work, out=expected) == 0
        assert report.run(work, since_days=days, use_git=True, checkout=work, out=actual) == 0
        assert actual.getvalue() == expected.getvalue()
print("large lookback reports: ok")
