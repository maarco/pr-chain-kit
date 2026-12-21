"""A remote ID ending in cd must not make the setup command look like the stage."""
import pathlib
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners
from chain.tests.test_remote_path_boundary import (
    test_ssh_drops_controller_readonly_binds as check_binds,
)


def test_remote_stage_with_cd_suffix(monkeypatch, tmp_path):
    monkeypatch.setattr(runners.uuid, "uuid4", lambda: SimpleNamespace(hex="0" * 30 + "cd"))
    check_binds(monkeypatch, tmp_path)


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
