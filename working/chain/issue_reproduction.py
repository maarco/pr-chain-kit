"""Validate independent issue reproduction evidence before changing issue state."""

import os
import re
import selectors
import subprocess
import time

import github


def run_bounded(argv, cwd, env, *, timeout=120, output_limit=16000):
    """Capture a bounded worker process; discard oversized or timed-out output."""
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("verification test timed out")
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fd, 4096)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        output.extend(chunk)
                        if len(output) > output_limit:
                            raise ValueError("verification test output exceeded limit")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("verification test timed out")
            code = process.wait(timeout=remaining)
        return code, output.decode("utf-8", errors="replace")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout:
            process.stdout.close()


def valid_pytest_command(argv, issue_text):
    """Permit only a directly named pytest target with harmless display flags."""
    if not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv):
        return False
    if argv[:1] in (["pytest"], ["pytest-3"]):
        args = argv[1:]
    elif len(argv) >= 3 and argv[0] in ("python", "python3") and argv[1:3] == ["-m", "pytest"]:
        args = argv[3:]
    else:
        return False
    targets = [arg for arg in args if not arg.startswith("-")]
    if len(targets) != 1 or any(arg.startswith("-") and arg not in ("-q", "-v", "-s") for arg in args):
        return False
    named = re.findall(r"(?<![\w./-])(?:[\w.-]+/)*test_[\w.-]+\.py(?:::[\w.\[\]-]+)*", issue_text)
    return targets[0] in named


def observe_runs(argv, runs, run):
    """Count controller-observed executions; never trust agent-reported counts."""
    inconclusive = {"result": "INCONCLUSIVE"}
    if (not isinstance(argv, list) or not argv or len(argv) > 32
            or type(runs) is not int or not 1 <= runs <= 100
            or any(not isinstance(arg, str) or not arg or len(arg) > 1000
                   or re.search(r"[;&|`$<>\n\r]", arg) or github.scrub(arg) != arg for arg in argv)
            or os.path.basename(argv[0]) in ("sh", "bash", "zsh", "fish", "dash", "env")
            or any(arg in ("-c", "-e", "--eval") for arg in argv[1:])):
        return inconclusive
    passed = failed = 0
    outputs = []
    for _ in range(runs):
        try:
            code, output = run(argv)
        except Exception:  # noqa: BLE001 -- unsupported or failed isolation is inconclusive
            return inconclusive
        if (type(code) is not int or code not in (0, 1) or not isinstance(output, str) or not output.strip()
                or github.scrub(output) != output):
            return inconclusive
        counts = re.findall(r"\b(\d+) (passed|failed)\b", output)
        if not counts or sum(int(count) for count, _ in counts) == 0:
            return inconclusive
        failures = sum(int(count) for count, kind in counts if kind == "failed")
        if (code == 0 and failures) or (code == 1 and not failures):
            return inconclusive
        passed += code == 0
        failed += code != 0
        outputs.append(output[:1000])
    return {"result": "OBSERVED", "runs": runs, "passed": passed, "failed": failed,
            "output": "\n".join(outputs)[:3000]}


def validate(evidence, expected_commit, expected_runs, *, test_named):
    """Return a fail-closed verdict for a verifier's structured evidence."""
    inconclusive = {"result": "INCONCLUSIVE"}
    if not isinstance(evidence, dict):
        return inconclusive
    if evidence.get("result") not in ("REPRODUCED", "NOT REPRODUCED"):
        return inconclusive
    if evidence.get("commit") != expected_commit:
        return inconclusive
    if any(not isinstance(evidence.get(key), str) or not evidence[key].strip()
           for key in ("command", "output")):
        return inconclusive
    counts = [evidence.get(key) for key in ("runs", "passed", "failed")]
    if any(type(value) is not int or value < 0 for value in counts):
        return inconclusive
    runs, passed, failed = counts
    if passed + failed != runs or (test_named and runs != expected_runs):
        return inconclusive
    if evidence["result"] == "NOT REPRODUCED" and failed:
        return inconclusive
    if test_named and evidence["result"] == "REPRODUCED" and not failed:
        return inconclusive
    return dict(evidence)
