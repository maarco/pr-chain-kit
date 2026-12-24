"""Read-only commands reject a missing work folder without creating it."""
import fixture_config  # noqa: E402,I001
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-issue-63-"))
work = tmp / "missing-work"
env = dict(os.environ)
env.update(
    HOME=str(tmp / "home"),
    KIT_WORK=str(work),
    PR_CHAIN_CONFIG=fixture_config.path(),
)

for args in (("status",), ("pick",), ("report", "--no-git")):
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "bin/pr-chain"), *args],
        check=False,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    expected = f"pr-chain: work folder does not exist: {work}"
    lines = (result.stdout + result.stderr).splitlines()
    if result.returncode != 1 or lines != [expected] or work.exists():
        print(
            f"FAIL {args[0]}: rc={result.returncode}, lines={lines!r}, "
            f"work_exists={work.exists()}"
        )
        sys.exit(1)
    print(f"ok   {args[0]} rejects missing work without creating it")

if (work / "scratch-home").exists():
    print("FAIL scratch-home was created")
    sys.exit(1)
print("ok   scratch-home remains absent")

result = subprocess.run(
    [sys.executable, "-B", str(ROOT / "bin/pr-chain"), "stop"],
    check=False,
    cwd=ROOT,
    env=env,
    capture_output=True,
    text=True,
)
if result.returncode != 0 or not work.is_dir() or not (work / "scratch-home").is_dir():
    print(f"FAIL stop did not initialize work: rc={result.returncode}, stderr={result.stderr!r}")
    sys.exit(1)
print("ok   stop creates missing work and scratch-home")

loop_work = tmp / "loop-work"
loop_env = dict(env, KIT_WORK=str(loop_work))
result = subprocess.run(
    [
        sys.executable,
        "-B",
        "-c",
        "import runpy, sys; runpy.run_path(sys.argv[1], run_name='issue_63_probe')",
        str(ROOT / "bin/pr-chain-loop"),
    ],
    check=False,
    cwd=ROOT,
    env=loop_env,
    capture_output=True,
    text=True,
)
if result.returncode != 0 or not loop_work.is_dir() or not (loop_work / "scratch-home").is_dir():
    print(f"FAIL loop did not initialize work: rc={result.returncode}, stderr={result.stderr!r}")
    sys.exit(1)
print("ok   loop startup creates missing work and scratch-home")
print("PASS")
