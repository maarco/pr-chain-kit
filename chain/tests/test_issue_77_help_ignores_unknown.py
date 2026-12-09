"""Provider command checks parse local CLI help without running the prompt."""
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-probe--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ.setdefault("PR_CHAIN_CONFIG", str(ROOT / "chain/tests/test-config.toml"))
os.environ.setdefault("KIT_WORK", str(TMP / "work"))
loader = importlib.machinery.SourceFileLoader("board77probe", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77probe", loader))
loader.exec_module(bd)
fakebin = TMP / "bin"
fakebin.mkdir()
called = TMP / "prompt-was-run"
cli = fakebin / "claude"
cli.write_text(f"#!/bin/sh\nif [ \"$1\" = --version ]; then echo '2.0.0 (Claude Code)'; exit 0; fi\ncase \"$*\" in *--pr-chain-invalid-validation-option*|*--pr-chain-validation-*-invalid-option*) exit 2;; esac\ncase \"$*\" in *--help*) echo 'Usage: Claude [options]\n--print\n--model'; exit 0;; esac\ntouch {called}\nexit 1\n")
cli.chmod(0o755)
os.environ["PATH"] = str(fakebin) + os.pathsep + os.environ.get("PATH", "")
assert bd.command_available("claude -p 'provider request' --model example") is True
assert not bd.command_available("claude -p --bogus-option 'provider request'"), "invalid option passed when help ignores it"
assert not called.exists(), "check invoked the agent prompt"
assert bd.command_available("zsh -lic \"claude -p 'provider request' --model example\"") is True
cli.write_text("#!/bin/sh\nexit 1\n")
cli.chmod(0o755)
assert bd.command_available("claude -p 'provider request' --model example") is False
print("PASS")
