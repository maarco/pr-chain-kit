"""Fold flake reports are recorded and reuse the issue for the same file."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import types

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as raw:
    os.environ["PR_CHAIN_CONFIG"] = str(root / "chain/tests/test-config.toml")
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
    output = json.dumps({"stage": "fold-flake", "test": "tests/test_x.py", "first": "failed", "retry": "passed"})
    pc.record_fold_flakes(7, output)
    pc.record_fold_flakes(8, output)
    assert len(rows) == 2 and rows[0]["test"] == "tests/test_x.py"
    assert rows[0]["first"] == "failed" and rows[0]["retry"] == "passed"
    assert "create" in calls[0] and "comment" in calls[1]
    assert "failed" in calls[1][-1] and "passed" in calls[1][-1]
print("fold flake ledger and issue reuse: PASS")
