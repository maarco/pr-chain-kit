"""The default legacy TOML is validated before updates queues an upgrade."""
import importlib
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "chain")]

chain_config = importlib.import_module("config")
updates = importlib.import_module("pr_chain_kit.updates")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        os.environ["HOME"] = str(home)
        os.environ["XDG_CONFIG_HOME"] = str(home / ".config")
        os.environ.pop("PR_CHAIN_CONFIG", None)
        legacy = home / ".config" / "pr-chain" / "pr-chain.toml"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("[repo\n", encoding="utf-8")
        assert chain_config._cfg_path() == legacy
        config_path = updates.default_config_path()
        assert config_path == legacy, f"updates selected {config_path}, not the default legacy TOML"

        root, final = home / "install", home / "staged"
        root.mkdir()
        chain_dir = final / "chain"
        chain_dir.mkdir(parents=True)
        (chain_dir / "config.py").write_text(
            "import os\n"
            "import tomllib\n"
            "from pathlib import Path\n"
            "def configure_standalone():\n"
            "    tomllib.loads(Path(os.environ['PR_CHAIN_CONFIG']).read_text(encoding='utf-8'))\n",
            encoding="utf-8",
        )
        with patch.object(updates, "_managed_root", return_value=root), \
             patch.object(updates, "_prepare_upgrade_locked", return_value=("0.1.13", {}, "0.1.14", final)), \
             patch.object(updates.migrations, "plan_migration", return_value={"breaking": False}), \
             patch.object(updates, "_commit_upgrade_request_locked", return_value={"requested": True}) as commit:
            try:
                updates.request_upgrade(root, config_path=config_path)
            except ValueError as exc:
                assert "configuration is not compatible" in str(exc), exc
            else:
                raise AssertionError("invalid default legacy TOML passed the compatibility probe")
            assert not commit.called, "invalid default legacy TOML requested an upgrade drain"
    print("default legacy TOML is validated before an upgrade drain: ok")


if __name__ == "__main__":
    main()
