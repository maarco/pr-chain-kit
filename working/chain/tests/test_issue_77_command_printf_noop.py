"""Stage selection rejects a no-op printf command despite its help signature."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-printf--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77printf", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.MODELS_FILE.write_text(json.dumps({"review": "old-model"}))
bd.COMMANDS_FILE.write_text(json.dumps({"noop": "printf <brief.md>"}))
bd.PROVIDERS_FILE.write_text(json.dumps({"noop": {
    "name": "noop", "billing": "subscription", "command": "cmd:noop", "fallbacks": [], "prices": {}
}}))

ok, message = bd.apply_config({"set_stage_provider": {"role": "review", "provider": "noop"}})
assert not ok, f"no-op printf provider accepted: {message}"
assert json.loads(bd.MODELS_FILE.read_text()) == {"review": "old-model"}
print("PASS")
