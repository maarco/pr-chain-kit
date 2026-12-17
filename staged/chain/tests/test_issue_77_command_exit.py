"""A stage switch rejects provider commands whose local version probe fails."""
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
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-exit--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77exit", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROVIDERS_FILE = TMP / "providers.json"

fakebin = TMP / "bin"
fakebin.mkdir()
failed = fakebin / "bad-agent"
failed.write_text("#!/bin/sh\nexit 99\n")
failed.chmod(0o755)
os.environ["PATH"] = str(fakebin) + os.pathsep + os.environ.get("PATH", "")

provider = {
    "name": "bad-provider",
    "billing": "subscription",
    "command": "cmd:bad",
    "prices": {"fake-model": {"input": 1, "output": 1}},
    "price_updated": "2026-11-30",
    "fallbacks": [],
}
bd.PROVIDERS_FILE.write_text(json.dumps({"bad-provider": provider}))

for command in ("bad-agent --version", "sh -c 'bad-agent --version'"):
    bd.COMMANDS_FILE.write_text(json.dumps({"bad": command}))
    bd.MODELS_FILE.write_text(json.dumps({"review": "old-model"}))
    ok, message = bd.apply_config({
        "set_stage_provider": {"role": "review", "provider": "bad-provider"}
    })
    assert not ok, message
    assert json.loads(bd.MODELS_FILE.read_text()) == {"review": "old-model"}

print("PASS")
