"""The updates CLI rejects unexpected arguments before running an action."""
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import DEFAULT, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

cli = import_module("pr_chain_kit.cli")
updates = import_module("pr_chain_kit.updates")

USAGE = "usage: pr-chain updates [status|check|upgrade|cancel|enable|disable|install <directory>]"
ACTIONS = ("status", "check", "upgrade", "cancel", "enable", "disable")


@pytest.mark.parametrize("action", ACTIONS)
def test_updates_reject_unexpected_arguments(monkeypatch, action):
    monkeypatch.setattr(sys, "argv", ["pr-chain", "updates", action, "--typo"])
    with patch.multiple(
        updates,
        root_for=DEFAULT,
        set_enabled=DEFAULT,
        default_config_path=DEFAULT,
        status=DEFAULT,
        check=DEFAULT,
        request_upgrade=DEFAULT,
        complete_upgrade_if_drained=DEFAULT,
        cancel_upgrade=DEFAULT,
    ) as mocked:
        mocked["root_for"].return_value = Path("/tmp/managed")
        with pytest.raises(SystemExit) as exc_info:
            cli.main()

        assert exc_info.value.code == USAGE
        for name in (
            "set_enabled",
            "status",
            "check",
            "request_upgrade",
            "complete_upgrade_if_drained",
            "cancel_upgrade",
        ):
            mocked[name].assert_not_called()


def test_request_upgrade_uses_effective_repo_override(tmp_path, monkeypatch):
    root = tmp_path / "managed"
    (root / "state").mkdir(parents=True)
    config = tmp_path / "pr-chain.toml"
    config.write_text('[repo]\nslug = "org/configured"\n', encoding="utf-8")
    release = tmp_path / "release"
    monkeypatch.setenv("KIT_REPO", "org/effective")
    monkeypatch.setattr(updates, "_managed_root", lambda path: Path(path))
    monkeypatch.setattr(updates, "_prepare_upgrade_locked", lambda *_args: ("v1", {}, "v2", release))
    monkeypatch.setattr(updates.migrations, "plan_migration", lambda *_args: {"breaking": False})
    monkeypatch.setattr(updates.migrations, "probe_config", lambda *_args: None)

    result = updates.request_upgrade(root, "v2", requested_by="cli", config_path=config)

    assert result["upgrade_request"]["repo_slug"] == "org/effective", result


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
