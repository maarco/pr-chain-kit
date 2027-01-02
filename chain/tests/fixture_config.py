"""The configuration every fixture test starts from: a private configuration folder for this test process.

Tests change models, prompts and board settings, so they must never share one folder. `path()` builds a fresh folder
from the kit's stock files plus test-settings.json the first time it is called, and returns its config.json. Each
fixture also gets a private work folder. Child processes get the same folder through PR_CHAIN_CONFIG. Loading this
module also gives the test check slots of its own.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_PATH = None
# The fold that runs a test holds the host's check slot. A fold that the test starts must not wait for that one (#799).
_SLOTS = tempfile.mkdtemp(prefix="pr-chain-test-slots-")
atexit.register(shutil.rmtree, _SLOTS, ignore_errors=True)
os.environ["PR_CHAIN_CHECK_SLOT_DIR"] = _SLOTS


def make(settings: dict | None = None, *, runner: str | None = "host") -> str:
    """A NEW private configuration folder built from `settings` (default: test-settings.json). Returns its config.json.
    Use it when a test needs its own settings: os.environ["PR_CHAIN_CONFIG"] = fixture_config.make({...}).

    runner="host" runs agents as plain child processes, so agent tests work on macOS and Linux alike (the stock runner
    needs Linux bubblewrap). Pass runner=None to keep whatever `settings` says."""
    private_default = settings is None
    sys.path.insert(0, str(ROOT / "chain"))
    import shared_config
    base = Path(tempfile.mkdtemp(prefix="pr-chain-test-config-"))
    atexit.register(shutil.rmtree, base, ignore_errors=True)
    if settings is None:
        settings = json.loads(Path(__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
    settings = json.loads(json.dumps(settings))
    paths = settings.setdefault("paths", {})
    work = paths.get("work")
    work_path = Path(work).expanduser() if isinstance(work, str) and work else None
    if (private_default or work_path is None or not work_path.is_absolute()
            or work_path.resolve().is_relative_to(Path.home().resolve())):
        paths["work"] = str(base / "work")
    if runner and "type" not in (settings.get("runner") or {}):
        settings["runner"] = {**(settings.get("runner") or {}), "type": runner}
    return str(shared_config.create_manifest(base / "config", ROOT, settings))


def start_at_pr_steps() -> None:
    """Make runs in THIS test process begin at `stop_check`, the first per-PR step, instead of the steps that pick and
    claim work on GitHub. Call it once, after the test has loaded bin/pr-chain (the configuration must be loaded).
    For tests that stub the per-PR steps and have no GitHub to talk to. The real start is checked by the shared_* tests."""
    import config
    config.SHARED_CONFIG["workflow"]["start"] = "stop_check"


def path() -> str:
    """The default private folder for this test process; every call returns the same one."""
    global _PATH
    if _PATH is None:
        _PATH = make()
    return _PATH
