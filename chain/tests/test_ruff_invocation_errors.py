"""A Ruff subprocess failure must not be reported as a clean check."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="ruff-invocation-error-")).resolve()
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_PYTHON"] = sys.executable

spec = importlib.util.spec_from_file_location("ruff_gate", ROOT / "chain/ruff_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
loader = importlib.machinery.SourceFileLoader("prchain", str(ROOT / "bin/pr-chain"))
chain = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(chain)


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


fake_ruff = TMP / "ruff-unavailable.py"
fake_ruff.write_text("import sys\nprint('No module named ruff', file=sys.stderr)\nraise SystemExit(1)\n")

gate_repo = TMP / "gate"
gate_repo.mkdir()
git(gate_repo, "init", "-q", "-b", "main")
(gate_repo / "README.md").write_text("base\n")
git(gate_repo, "add", "README.md")
git(gate_repo, "commit", "-m", "base")
(gate_repo / "sample.py").write_text("import os\nprint('bad')\n")
git(gate_repo, "add", "sample.py")
gate_findings = gate.staged_findings(gate_repo, [sys.executable, str(fake_ruff)])
assert gate_findings and "Ruff could not run" in gate_findings[0], gate_findings

added_repo = TMP / "added"
added_repo.mkdir()
git(added_repo, "init", "-q", "-b", "main")
(added_repo / "README.md").write_text("base\n")
git(added_repo, "add", "README.md")
git(added_repo, "commit", "-m", "base")
base = git(added_repo, "rev-parse", "HEAD")
(added_repo / "sample.py").write_text("print('bad')\n")
git(added_repo, "add", "sample.py")
git(added_repo, "commit", "-m", "add sample")
head = git(added_repo, "rev-parse", "HEAD")
fake_command = TMP / "ruff-command"
fake_command.write_text("#!/bin/sh\nprintf 'No module named ruff\\n' >&2\nexit 1\n")
fake_command.chmod(0o755)
chain.PY = fake_command
with patch.object(chain.shutil, "which", return_value=None):
    added_findings = chain.ruff_added(added_repo, base, head, ["sample.py"])
assert added_findings and added_findings[0].startswith("ruff could not run:"), added_findings

print("test_ruff_invocation_errors: PASS (both Ruff runners surface startup errors)")
