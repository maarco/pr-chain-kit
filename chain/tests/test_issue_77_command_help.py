"""Provider validation checks parsed CLI arguments without running a prompt."""
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-help--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77help", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
fakebin = TMP / "bin"
fakebin.mkdir()
called = TMP / "prompt-was-run"
cli = fakebin / "claude"
cli.write_text(f"#!/bin/sh\n[ \"$1\" = --version ] && exit 0\ncase \"$*\" in *--bogus*|*--pr-chain-invalid-validation-option*) exit 2;; esac\ncase \"$*\" in *--help*) exit 0;; esac\ntouch {called}\nexit 2\n")
cli.chmod(0o755)
os.environ["PATH"] = str(fakebin) + os.pathsep + os.environ.get("PATH", "")
assert not bd.command_available("claude --bogus-option -p 'prompt'"), "unknown CLI option passed validation"
assert not called.exists(), "validation invoked the agent prompt"
print("PASS")
