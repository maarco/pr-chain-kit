"""The no-PR issue-branch hold has a validated configurable age."""
import importlib
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")

with tempfile.TemporaryDirectory(prefix="issue453-config-") as tmp:
    cfg = config.Cfg()
    cfg.load({}, env={}, near=pathlib.Path(tmp), fallback=pathlib.Path(tmp))
    assert cfg.issue_branch_hold_days == 3.0
    cfg.load({"issues": {"branch_without_pr_days": 1.5}}, env={}, near=pathlib.Path(tmp), fallback=pathlib.Path(tmp))
    assert cfg.issue_branch_hold_days == 1.5
    for value in (True, -1, float("inf"), float("nan"), "3"):
        try:
            cfg.load({"issues": {"branch_without_pr_days": value}}, env={}, near=pathlib.Path(tmp), fallback=pathlib.Path(tmp))
        except SystemExit:
            pass
        else:
            raise AssertionError(f"invalid branch_without_pr_days accepted: {value!r}")
print("issue branch configuration: PASS")
