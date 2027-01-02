"""#504: the two self-hosted macOS runners share one machine. With one test file per core on each runner, two
overlapping runs started twice as many test files as the machine has cores, and tests that wait on a subprocess with
a fixed limit ran out of time. The Tests step takes a quarter of the cores on a self-hosted runner, and the takeover
wait in the resume integration test leaves room for a slow host."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
ci = (ROOT / ".github/workflows/ci.yml").read_text()
step = re.search(r"(?ms)^      - name: Tests\n(.*?)(?=^      - name: |^      # Most chain tests)", ci)
assert step, "ci.yml has no Tests step"
body = step.group(1)
assert re.search(r"SELF_HOSTED:\s*\$\{\{\s*runner\.environment != 'github-hosted'\s*\}\}", body), (
    "the Tests step must know whether it runs on a self-hosted runner"
)
assert 'xargs -P "$jobs"' in body, "the Tests step must take its parallelism from $jobs"
assert 'xargs -P "$(getconf' not in body, "the Tests step must not start one file per core unconditionally"

# Run the step's own job-count lines, so the arithmetic is checked and not only the text.
count = "\n".join(line.strip() for line in body.splitlines() if re.match(r"\s*(jobs=|if \[ \"\$SELF_HOSTED\")", line))
assert count.count("\n") == 1, f"expected the two job-count lines, found: {count!r}"
for self_hosted, cores, expected in (("true", 12, 3), ("false", 12, 12), ("true", 1, 1), ("true", 3, 1)):
    script = f'getconf() {{ echo {cores}; }}\n{count}\necho "$jobs"'
    out = subprocess.run(["sh", "-c", script], env={"SELF_HOSTED": self_hosted, "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == str(expected), f"self-hosted={self_hosted} cores={cores}: {out} jobs, expected {expected}"

resume = (ROOT / "chain/tests/test_shared_resume_integration.py").read_text()
limit = re.search(r"def wait_for\(path: Path, process: subprocess\.Popen, timeout: float = (\d+)\)", resume)
assert limit and int(limit.group(1)) >= 120, "wait_for must allow at least 120 seconds per marker"

shared_cli = (ROOT / "chain/tests/test_shared_transport_cli.py").read_text()
child = re.search(r"(?ms)^    def run_child\(self, mode\):\n(.*?)(?=^    def test_)", shared_cli)
child_timeout = re.search(r"\btimeout=(\d+),", child.group(1)) if child else None
assert child_timeout and int(child_timeout.group(1)) >= 180, (
    "the shared macOS runner needs up to 180 seconds for a transport CLI child"
)
print("PASS")
