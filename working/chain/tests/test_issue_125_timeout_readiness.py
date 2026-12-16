"""Issue #125: the descendant timeout test must survive slow child startup."""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
TEST = ROOT / "chain" / "tests" / "test_issue_70_safety.py"

failures = []
for _ in range(4):
    workers = [subprocess.Popen([sys.executable, "-B", str(TEST)], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True) for _ in range(2)]
    results = [worker.communicate()[0] for worker in workers]
    failures.extend((worker.returncode, output) for worker, output in zip(workers, results)
                    if worker.returncode != 0)
assert not failures, failures
