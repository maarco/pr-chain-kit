"""#960: no CI step may fail because an earlier job on the same Mac left files behind, also files that cannot be removed."""
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[2]


def step_script(name):
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    step = re.search(rf"(?ms)^      - name: {re.escape(name)}\n(.*?)(?=^      - name: |\Z)", workflow)
    assert step, f"ci.yml has no step {name}"
    run = re.search(r"(?m)^        run: \|\n((?:^          .*\n?)+)", step.group(1))
    assert run, f"the step {name} has no run script"
    return textwrap.dedent(run.group(1))


def test_setup_passes_when_the_last_home_cannot_be_removed():
    script = step_script("Python and a throwaway HOME on the self-hosted Mac").replace("${{ matrix.python }}", "3.14")
    with tempfile.TemporaryDirectory(prefix="issue-960-") as raw:
        root = pathlib.Path(raw)
        (root / "bin").mkdir()
        uv = root / "bin/uv"
        uv.write_text('#!/bin/sh\nfor arg do target=$arg; done\nmkdir -p "$target/bin"\n', encoding="utf-8")
        uv.chmod(0o755)
        homes = []
        for job in ("first", "second"):
            job_env = root / f"{job}-env"
            env = {**os.environ, "RUNNER_TEMP": str(root), "GITHUB_ENV": str(job_env), "GITHUB_PATH": str(root / f"{job}-path"),
                   "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}"}
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], env=env, capture_output=True, text=True)
            assert result.returncode == 0, f"the {job} job failed: {result.stderr[-600:].replace(raw, '$RUNNER_TEMP')}"
            home = pathlib.Path(dict(line.split("=", 1) for line in job_env.read_text().splitlines())["HOME"])
            assert home.is_dir() and not list(home.iterdir()), f"the {job} job has no fresh HOME"
            homes.append(home)
            # A folder without write permission stands for one that a process of the last job still writes to: rm fails on both.
            locked = home / "busy"
            locked.mkdir()
            (locked / "file").write_text("left behind", encoding="utf-8")
            locked.chmod(0o500)
        for home in homes:
            (home / "busy").chmod(0o700)


def test_config_check_runs_twice_in_one_temporary_folder():
    script = step_script("Verify workflow configuration matches the kit")

    with tempfile.TemporaryDirectory(prefix="issue-960-") as raw:
        # The step calls `python`, which a machine may have only as python3.
        bin_dir = pathlib.Path(raw) / "bin"
        bin_dir.mkdir()
        (bin_dir / "python").symlink_to(sys.executable)
        runner_temp = pathlib.Path(raw) / "runner-temp"
        runner_temp.mkdir()
        env = {**os.environ, "RUNNER_TEMP": str(runner_temp), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        for job in ("first", "second"):
            result = subprocess.run(
                ["bash", "-e", "-o", "pipefail", "-c", script], cwd=ROOT, env=env, capture_output=True, text=True,
            )
            assert result.returncode == 0, f"the {job} job failed: {result.stderr[-600:]}"


test_setup_passes_when_the_last_home_cannot_be_removed()
test_config_check_runs_twice_in_one_temporary_folder()
print("PASS")
