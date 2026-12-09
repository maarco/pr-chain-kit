"""The remote stage selectors must ignore a setup path ending in cd."""
import builtins
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners
from chain.tests import test_issue_81_remote_home, test_issue_81_remote_profile_binds


@pytest.mark.parametrize(("module", "test_name"), [
    (test_issue_81_remote_home, "test_ssh_maps_readonly_sandbox_home"),
    (test_issue_81_remote_profile_binds, "test_remote_runners_drop_controller_profile_binds"),
])
def test_stage_selector_with_cd_suffix(monkeypatch, tmp_path, module, test_name):
    monkeypatch.setattr(runners.uuid, "uuid4", lambda: SimpleNamespace(hex="0" * 30 + "cd"))

    def check_selected_stage(commands):
        selected = builtins.next(commands)
        assert selected.startswith("cd "), selected
        return selected

    monkeypatch.setattr(module, "next", check_selected_stage, raising=False)
    getattr(module, test_name)(monkeypatch, tmp_path)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
