"""Commands referenced by provider entries or fallbacks cannot be deleted."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-delete--prc"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("board77delete", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77delete", loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROFILES_FILE = TMP / "profiles.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.COMMANDS_FILE.write_text(json.dumps({"primary": "fake-primary <brief.md>", "backup": "fake-backup <brief.md>"}))
bd.PROVIDERS_FILE.write_text(json.dumps({
    "primary": {"command": "cmd:primary", "fallbacks": ["backup"]},
    "backup": {"command": "cmd:backup", "fallbacks": []},
}))
ok, message = bd.apply_config({"delete_command": "backup"})
assert not ok and "provider" in message, (ok, message)
assert "backup" in json.loads(bd.COMMANDS_FILE.read_text())
print("PASS")
shutil.rmtree(TMP, ignore_errors=True)
