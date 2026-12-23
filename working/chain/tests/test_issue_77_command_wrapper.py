"""Provider selection rejects launchers whose configured target is unusable."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-wrapper--prc"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77wrapper", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.COMMANDS_FILE.write_text(json.dumps({"wrapped": "env PROVIDER_CLI=/definitely/missing/provider_cli <brief.md>"}))
bd.PROVIDERS_FILE.write_text(json.dumps({"wrapped": {"name": "wrapped", "billing": "subscription",
                                                        "command": "cmd:wrapped", "fallbacks": [], "prices": {}}}))
ok, message = bd.apply_config({"set_stage_provider": {"role": "review", "provider": "wrapped"}})
assert not ok, message
assert not bd.MODELS_FILE.exists() or "review" not in json.loads(bd.MODELS_FILE.read_text())
print("PASS")
shutil.rmtree(TMP, ignore_errors=True)
