"""Issue #76: estimate issue batch spend from recorded agent runs."""
import fixture_config  # noqa: E402,I001
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="issue76-spend--"))
WORK = TMP / "work"
WORK.mkdir()
rows = []
for i, role in enumerate(("build", "review", "fix", "gate") * 3):
    rows.append({"stage": "agent", "role": role, "model": f"{role}-model", "tokens": 1000 + i * 100,
                 "cost": 0.01 + i * 0.001, "secs": 60 + i * 10, "ts": "2026-11-01T00:00:00"})
(WORK / "ledger.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
env = os.environ.copy()
env.update(KIT_WORK=str(WORK), PR_CHAIN_CONFIG=fixture_config.path())
cmd = [sys.executable, "-B", str(ROOT / "bin/pr-chain"), "simulate-spend", "101", "102", "--build-model", "build-model",
       "--review-model", "review-model", "--fix-model", "fix-model", "--gate-model", "gate-model", "--review-rounds", "2"]
result = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
assert result.returncode == 0, result.stderr
assert "Issues: #101, #102" in result.stdout, result.stdout
assert "Tokens: " in result.stdout and "-$" not in result.stdout and "Time:" in result.stdout, result.stdout
assert "build-model (3 runs)" in result.stdout, result.stdout

cmd = [sys.executable, "-B", str(ROOT / "bin/pr-chain"), "simulate-spend", "101", "101", "--build-model", "build-model",
       "--review-model", "review-model", "--fix-model", "fix-model", "--gate-model", "gate-model", "--review-rounds", "2"]
result = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
assert result.returncode == 0, result.stderr
assert "Tokens: 5,700–9,700" in result.stdout, result.stdout

cmd = [sys.executable, "-B", str(ROOT / "bin/pr-chain"), "simulate-spend", "999", "--build-model", "missing"]
result = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
assert result.returncode == 0, result.stderr
assert "build: unknown" in result.stdout, result.stdout
print("issue #76 spend simulation checks passed")
