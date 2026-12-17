"""Provider selection rejects arguments that are not valid for the provider CLI."""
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
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-subcommand--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77subcommand", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.COMMANDS_FILE.write_text(json.dumps({"bad": "git definitely-not-a-git-subcommand <brief.md>"}))
bd.PROVIDERS_FILE.write_text(json.dumps({"bad": {"name": "bad", "billing": "subscription",
                                             "command": "cmd:bad", "fallbacks": [], "prices": {}}}))
bd.MODELS_FILE.write_text(json.dumps({"review": "old-model"}))
ok, message = bd.apply_config({"set_stage_provider": {"role": "review", "provider": "bad"}})
assert not ok, message
assert json.loads(bd.MODELS_FILE.read_text()) == {"review": "old-model"}
print("PASS")
