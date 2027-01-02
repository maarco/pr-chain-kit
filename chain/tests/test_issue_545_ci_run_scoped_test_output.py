"""#545: a cancelled run must not leave markers for a later run on the same workspace."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
ci = (ROOT / ".github/workflows/ci.yml").read_text()
step = re.search(r"(?ms)^      - name: Tests\n(.*?)(?=^      - name: |^      # Most chain tests)", ci)
assert step, "ci.yml has no Tests step"
body = step.group(1)

setup = re.search(
    r"(?ms)^      - name: Python and a throwaway HOME on the self-hosted Mac\n(.*?)(?=^      - name: )",
    ci,
)
assert setup, "ci.yml has no self-hosted Mac Python setup step"
assert 'echo "TMPDIR=$RUNNER_TEMP" >> "$GITHUB_ENV"' in setup.group(1), (
    "self-hosted Mac tests must use the job-owned temporary directory"
)

assert 'run_dir="$(mktemp -d "$RUNNER_TEMP/pr-chain-tests.XXXXXX")"' in body, (
    "the Tests step must create a unique run directory under RUNNER_TEMP"
)
assert 'xargs -P "$jobs" -I{} sh -c' in body and '_ {} "$run_dir"' in body, (
    "each test process must receive this run's result directory"
)
assert ' > "$2/$1.log" 2>&1 || touch "$2/$1.failed"' in body, (
    "test logs and failure markers must be written inside the run directory"
)
assert 'if [ -e "$run_dir/$t.failed" ]' in body, "the report must read this run's failure markers"
assert 'tail -40 "$run_dir/$t.log"' in body, "the report must read this run's logs"
assert "rm -f chain/tests/*.failed" not in body, "the Tests step must not share markers in the workspace"
print("PASS")
