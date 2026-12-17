"""Provider selection checks a configured interpreter script, not only its interpreter."""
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
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-script--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77script", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
script = TMP / "provider_cli.py"
script.write_text("raise SystemExit(99)\n")
bd.COMMANDS_FILE.write_text(json.dumps({"broken": f"python3 {script} <brief.md>"}))
bd.PROVIDERS_FILE.write_text(json.dumps({"broken": {"name": "broken", "billing": "subscription",
                                                "command": "cmd:broken", "prices": {}, "fallbacks": []}}))
bd.MODELS_FILE.write_text(json.dumps({"review": "old-model"}))
ok, message = bd.apply_config({"set_stage_provider": {"role": "review", "provider": "broken"}})
assert not ok, message
assert json.loads(bd.MODELS_FILE.read_text()) == {"review": "old-model"}
print("PASS")
