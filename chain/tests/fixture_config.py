"""The configuration every fixture test starts from: a private configuration folder for this test process.

Tests change models, prompts and board settings, so they must never share one folder. `path()` builds a fresh folder
from the kit's stock files plus test-settings.json the first time it is called, and returns its config.json. Child
processes get the same folder through PR_CHAIN_CONFIG.
"""
import atexit
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_PATH = None


def make(settings: dict | None = None) -> str:
    """A NEW private configuration folder built from `settings` (default: test-settings.json). Returns its config.json.
    Use it when a test needs its own settings: os.environ["PR_CHAIN_CONFIG"] = fixture_config.make({...})."""
    sys.path.insert(0, str(ROOT / "chain"))
    import shared_config
    base = Path(tempfile.mkdtemp(prefix="pr-chain-test-config-"))
    atexit.register(shutil.rmtree, base, ignore_errors=True)
    if settings is None:
        settings = json.loads(Path(__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
    return str(shared_config.create_manifest(base / "config", ROOT, settings))


def path() -> str:
    """The default private folder for this test process; every call returns the same one."""
    global _PATH
    if _PATH is None:
        _PATH = make()
    return _PATH
