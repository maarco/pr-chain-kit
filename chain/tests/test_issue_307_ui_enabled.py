"""UI review configuration accepts only TOML booleans."""
import importlib
import pathlib
import sys
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")


def load(source):
    cfg = config.Cfg()
    cfg.load(tomllib.loads(source), env={}, near=ROOT, fallback=ROOT, folder=ROOT)
    return cfg.ui_enabled


def main():
    assert load("") is True
    assert load("[ui]\nenabled = true\n") is True
    assert load("[ui]\nenabled = false\n") is False
    for value in ('"false"', '"true"', '""', '"非ASCII"', '1', '0', '[]'):
        try:
            load(f"[ui]\nenabled = {value}\n")
        except SystemExit as error:
            assert "[ui] enabled must be a boolean" in str(error)
        else:
            raise AssertionError(f"[ui] enabled = {value} must be rejected")
    print("ui.enabled configuration: ok")


if __name__ == "__main__":
    main()
