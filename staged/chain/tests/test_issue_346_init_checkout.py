"""Init persists the checkout it validated, independent of the config location."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    checkout = work / 'checkout café "quoted"'
    checkout.mkdir()
    tools = work / "tools"
    tools.mkdir()
    for name in ("git", "gh", "codex"):
        tool = tools / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    env = os.environ.copy()
    env.pop("PR_CHAIN_CONFIG", None)
    env.pop("KIT_CHECKOUT", None)
    env.update(HOME=str(work), XDG_CONFIG_HOME=str(work / "config"), PATH=str(tools), PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [sys.executable, "-B", "-m", "pr_chain_kit.cli", "init"],
        input=f"owner/project\n{checkout.name}\nalice\nbot\nci/tests\n",
        cwd=work, env=env, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    result = subprocess.run(
        [sys.executable, "-B", "-c", "import config; config.configure_standalone(); print(config.CFG.checkout)"],
        cwd=ROOT, env={**env, "PYTHONPATH": str(ROOT / "chain")}, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).resolve() == checkout.resolve(), result.stdout
print("issue 346 init checkout: ok")
