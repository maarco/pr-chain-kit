"""A timeout racing an exited agent group still returns the timeout status on macOS."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="timeout-kill-group--prc"))
work = tmp / "work"
work.mkdir()
os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK=str(work),
    PR_CHAIN_WT_ROOT=str(tmp / "wt"),
)
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_timeout_test", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_timeout_test", loader))
loader.exec_module(pc)
pc.runner = lambda model: ("stub", "stub")
pc.agent_cmd = lambda *args, **kwargs: [sys.executable, "-c", "import os; os._exit(0)"]
pc.AGENT_TIMEOUT = 0

real_killpg, real_platform = os.killpg, sys.platform
os.killpg = lambda *_args: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted"))
sys.platform = "darwin"
try:
    result = pc._run_agent("fix", None, tmp / "brief.md", tmp, tmp / "out", 131, tmp)
finally:
    os.killpg, sys.platform = real_killpg, real_platform
    shutil.rmtree(tmp, ignore_errors=True)

assert result["rc"] == 124, result
print("timeout result rc=124")
