"""A legacy STOP-file hold survives config migration even with a false flag (#647)."""
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")


def main():
    os.environ.pop("KIT_WORK", None)
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        old_work = tmp / "old-work"
        state_dir = old_work / "prs" / "647"
        state_dir.mkdir(parents=True)
        saved = {"status": "STOPPED", "why": "STOP file", "operator_stopped": False, "head": "abc"}
        (state_dir / "STATE.json").write_text(json.dumps(saved), encoding="utf-8")
        old = tmp / "pr-chain.toml"
        old.write_text(f'[repo]\nslug = "owner/name"\n[paths]\nwork = "{old_work}"\n', encoding="utf-8")
        destination = tmp / "config"
        config.migrate_legacy_config(old, destination)
        migrated = destination.with_name(destination.name + "-work") / "prs" / "647" / "STATE.json"
        assert migrated.is_file(), "legacy operator STOP-file hold was dropped during config migration"
        assert json.loads(migrated.read_text(encoding="utf-8")) == saved
    print("PASS: legacy STOP-file holds survive config migration")


if __name__ == "__main__":
    main()
