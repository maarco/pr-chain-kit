"""Issue #126: fail the descendant test when its child PID was never published."""
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
source = (ROOT / "chain/tests/test_issue_70_safety.py").read_text()
timeout = "pc.AGENT_TIMEOUT = 5.0"
assert timeout in source, "timeout test budget changed"
source = source.replace(timeout, "pc.AGENT_TIMEOUT = 0.01", 1)
original = 'f"open({str(pidfile)!r},\'w\').write(str(p.pid)); time.sleep(60)"'
delayed = 'f"time.sleep(1); open({str(pidfile)!r},\'w\').write(str(p.pid)); time.sleep(60)"'
assert original in source, "timeout test child command changed"
source = source.replace(original, delayed, 1)
with tempfile.NamedTemporaryFile(mode="w", suffix=".py", dir=pathlib.Path(__file__).parent,
                                 delete=False, encoding="utf-8") as script:
    script.write(source)
    script_path = pathlib.Path(script.name)
try:
    result = subprocess.run([sys.executable, "-B", str(script_path)], cwd=ROOT,
                            env=os.environ.copy(), capture_output=True, text=True, timeout=20, check=False)
finally:
    script_path.unlink(missing_ok=True)
assert result.returncode != 0, "safety test passed when the child PID was missing"
assert "FileNotFoundError" in result.stderr, result.stderr
