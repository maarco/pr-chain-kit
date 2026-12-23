"""Provider selection rejects a configured command that cannot start its CLI."""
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
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-effective--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77effective", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77effective", loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.COMMANDS_FILE.write_text(json.dumps({"broken": "python3 /definitely/missing/provider_cli.py <brief.md>"}))
bd.PROVIDERS_FILE.write_text(json.dumps({"broken": {"command": "cmd:broken"}}))
ok, message = bd.apply_config({"set_stage_provider": {"role": "review", "provider": "broken"}})
assert not ok, message
assert not bd.MODELS_FILE.exists() or "review" not in json.loads(bd.MODELS_FILE.read_text())
print("PASS")
