"""Provider configuration and stage checks use local fakes only."""
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="providers--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["PR_CHAIN_MODELS_FILE"] = str(TMP / "models.json")
os.environ["KIT_WORK"] = str(TMP / "work")
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("board77", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77", loader))
loader.exec_module(bd)
bd.MODELS_FILE = TMP / "models.json"
bd.COMMANDS_FILE = TMP / "commands.json"
bd.PROFILES_FILE = TMP / "profiles.json"
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.RATES_FILE = TMP / "rates.json"

# The command is a local fake; checking its argument parser must not invoke its prompt path.
fakebin = TMP / "bin"
fakebin.mkdir()
fake = fakebin / "claude"
fake.write_text("#!/bin/sh\nif [ \"$1\" = --version ]; then echo '2.0.0 (Claude Code)'; exit 0; fi\ncase \"$*\" in *--pr-chain-invalid-validation-option*|*--pr-chain-validation-*-invalid-option*) exit 2;; esac\ncase \"$*\" in *--help*) echo 'Usage: claude [options]\n--print\n--model'; exit 0;; esac\nexit 99\n")
fake.chmod(0o755)
os.environ["PATH"] = str(fakebin) + os.pathsep + os.environ.get("PATH", "")
provider = {
    "name": "local-fake",
    "billing": "subscription",
    "command": "cmd:local",
    "prices": {"fake-model": {"input": 1.25, "output": 4.5}},
    "price_updated": "2026-11-30",
    "fallbacks": [],
}

assert bd.validate_provider(provider) is None
assert bd.validate_provider({**provider, "billing": "mystery"})
assert bd.command_available("claude -p 'provider request'") is True
assert bd.command_available("missing-agent -p 'provider request'") is False
ok, message = bd.apply_config({"save_provider": provider})
assert ok, message
saved = json.loads(bd.PROVIDERS_FILE.read_text())
assert saved["local-fake"]["billing"] == "subscription"
assert bd.validate_provider({**provider, "name": "duplicate"}) == "provider command is already used by local-fake"
# Stage selection checks the provider command before changing models.json.
bd.COMMANDS_FILE.write_text(json.dumps({"local": "claude -p <brief.md>"}))
ok, message = bd.apply_config({"set_stage_provider": {"role": "review", "provider": "local-fake"}})
assert ok, message
assert json.loads(bd.MODELS_FILE.read_text())["review"] == "cmd:local"
# Missing and stale provider price metadata warns while unknown cost remains null.
state = bd.provider_state(today="2026-11-30")
assert state["providers"]["local-fake"]["price_warning"] is None
assert state["unknown_cost"] is None
saved["local-fake"]["price_updated"] = "2025-01-01"
bd.PROVIDERS_FILE.write_text(json.dumps(saved))
state = bd.provider_state(today="2026-11-30")
assert state["providers"]["local-fake"]["price_warning"]
print("PASS")
