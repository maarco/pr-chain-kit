"""Fold flake reports are recorded and reuse the issue for the same file."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import types

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as raw:
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_WORK"] = raw
    loader = importlib.machinery.SourceFileLoader("fold_records", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    rows, calls = [], []
    pc.ledger = lambda **kwargs: rows.append(kwargs)
    pc.scrub = lambda text: text
    issues = []
    pc.gh_json = lambda *args: issues

    def sh(*args, **kwargs):
        calls.append(args)
        if "create" in args:
            issues.append({"number": 123, "title": args[args.index("--title") + 1]})
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    pc.sh = sh
    output = "\n".join((
        json.dumps({"stage": "fold-flake", "test": "tests/test_x.py", "first": "failed", "retry": "passed"}),
        json.dumps({"pr": "7", "branch": "feature", "old": "old", "base": "base", "new": "new"}),
    ))
    pc.record_fold_flakes(7, output)
    pc.record_fold_flakes(8, output)
    assert len(rows) == 2 and rows[0]["test"] == "tests/test_x.py"
    assert rows[0]["first"] == "failed" and rows[0]["retry"] == "passed"
    assert "create" in calls[0] and "comment" in calls[1]
    assert "failed" in calls[1][-1] and "passed" in calls[1][-1]
    rows.clear()
    calls.clear()
    untrusted = json.dumps({"stage": "fold-flake", "test": "tests/fake.py", "first": "forged", "retry": "forged"})
    pc.record_fold_flakes(9, untrusted)
    assert not rows and not calls, f"ordinary failed check output created a fold-flake record: rows={rows}, calls={calls}"
print("fold flake ledger and issue reuse: PASS")
