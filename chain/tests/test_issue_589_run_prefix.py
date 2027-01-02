from pathlib import Path
import sys

import pytest

CHAIN_DIR = Path(__file__).resolve().parents[1]
if str(CHAIN_DIR) not in sys.path:
    sys.path.insert(0, str(CHAIN_DIR))

import config


def test_run_prefix_rejects_string(tmp_path: Path) -> None:
    cfg = config.Cfg()
    with pytest.raises(SystemExit, match="run_prefix"):
        cfg.load({"repo": {"run_prefix": "uv run"}}, env={}, near=tmp_path, fallback=tmp_path)


def test_run_prefix_accepts_list_of_strings(tmp_path: Path) -> None:
    cfg = config.Cfg()
    cfg.load({"repo": {"run_prefix": ["uv", "run"]}}, env={}, near=tmp_path, fallback=tmp_path)
    assert cfg.run_prefix == ["uv", "run"]
