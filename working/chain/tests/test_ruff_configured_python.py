"""The added-line gate uses the same Ruff as the staged hook."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_PYTHON"] = sys.executable
loader = importlib.machinery.SourceFileLoader("prchain_configured_ruff", str(ROOT / "bin/pr-chain"))
chain = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(chain)

with tempfile.TemporaryDirectory(prefix="configured-ruff-") as directory:
    root = Path(directory)
    repo = root / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["E702"]\n')

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "core.hooksPath=/dev/null", *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    (repo / "README.md").write_text("base\n")
    git("add", "README.md")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (repo / "sample.py").write_text("print(1); print(2)\n")
    git("add", "sample.py")
    git("commit", "-qm", "add violation")
    head = git("rev-parse", "HEAD")

    configured = root / "configured"
    configured.mkdir()
    interpreter = configured / "python"
    interpreter.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n")
    interpreter.chmod(0o755)
    path_bin = root / "path-bin"
    path_bin.mkdir()
    other_ruff = path_bin / "ruff"
    other_ruff.write_text("#!/bin/sh\nprintf '[]\\n'\n")
    other_ruff.chmod(0o755)
    os.environ["PATH"] = str(path_bin) + os.pathsep + os.environ.get("PATH", "")
    chain.PY = str(interpreter)
    findings = chain.ruff_added(repo, base, head, ["sample.py"])
    assert any(" E702 " in finding for finding in findings), findings

print("test_ruff_configured_python: PASS (configured Ruff detects E702 despite PATH Ruff)")
