"""Supervised controls are opt-in and reject ambiguous configuration."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config

with tempfile.TemporaryDirectory(prefix='control-config-') as tmp:
    root = Path(tmp)
    cfg = config.Cfg()
    cfg.load({}, env={}, near=root, fallback=root)
    assert cfg.supervised_controls is False
    cfg.load({'agent': {'supervised_controls': True}}, env={}, near=root, fallback=root)
    assert cfg.supervised_controls is True
    for value in ('true', 1, [], None):
        try:
            cfg.load({'agent': {'supervised_controls': value}}, env={}, near=root, fallback=root)
        except SystemExit:
            pass
        else:
            raise AssertionError(f'invalid supervised_controls accepted: {value!r}')
print('control configuration: PASS')
