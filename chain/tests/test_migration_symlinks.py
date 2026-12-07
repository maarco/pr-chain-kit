"""Migration keeps symlink-managed configurations intact, including on rollback."""
import importlib
import json
import pathlib
import sys
import tempfile
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
migrations = importlib.import_module("pr_chain_kit.migrations")
updates = importlib.import_module("pr_chain_kit.updates")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp)
        release = base / "release"
        (release / "chain").mkdir(parents=True)
        manifest = {"schema_version": 1, "releases": [{"version": "0.2.0", "changes": [{
            "id": "mode", "kind": "rename", "old_key": "land.old", "key": "land.mode",
            "type": "string", "suggested_value": "batch",
        }]}]}
        (release / "chain" / "migrations.json").write_text(json.dumps(manifest), encoding="utf-8")
        target = base / "target" / "real.toml"
        target.parent.mkdir()
        original = '[land]\nold = "legacy"\n'
        target.write_text(original, encoding="utf-8")
        target.chmod(0o640)
        intermediate = base / "middle.toml"
        intermediate.symlink_to("target/real.toml")
        link = base / "config.toml"
        link.symlink_to("middle.toml")

        for _ in range(2):
            before = target.read_text(encoding="utf-8")
            result = migrations.apply_migration("v0.1.0", "v0.2.0", release, link, {})
            assert link.is_symlink() and intermediate.is_symlink(), "migration replaced a symlink"
            assert result["config_path"] == str(link)
            assert pathlib.Path(result["backup"]).read_text(encoding="utf-8") == before
            assert target.read_text(encoding="utf-8") == '[land]\nmode = "legacy"\n'
            assert target.stat().st_mode & 0o777 == 0o640

        target.write_text(original, encoding="utf-8")
        root = base / "managed"
        root.mkdir()
        with patch.object(updates, "_managed_root", return_value=root), \
             patch.object(updates, "_prepare_upgrade_locked", return_value=("v0.1.0", {}, "v0.2.0", release)), \
             patch.object(updates, "_commit_upgrade_request_locked", side_effect=RuntimeError("queue failed")):
            try:
                updates.migrate_and_request_upgrade(root, config_path=link)
            except RuntimeError as exc:
                assert str(exc) == "queue failed"
            else:
                raise AssertionError("failed queue must propagate its error")
        assert link.is_symlink() and intermediate.is_symlink(), "rollback replaced a symlink"
        assert target.read_text(encoding="utf-8") == original
        assert target.stat().st_mode & 0o777 == 0o640
    print("migration symlinks: apply, repeat, backup and rollback: ok")


if __name__ == "__main__":
    main()
