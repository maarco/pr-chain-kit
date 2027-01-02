"""Fold merge checks share host-wide slots across repositories and survive holder death."""
import json
import os
import pathlib
import selectors
import signal
import subprocess
import sys
import time

import fixture_config

PATIENCE = 120  # ends a hang; every wait stops as soon as its event happens, so a busy computer only takes longer
HOLD = 600  # how long a holding check may hold its slot: longer than all waits of one test together
CHECK_LIMIT = 15  # the limit of a waiting check: the tests let it wait longer than this before its slot is free


def _run(*args, cwd=None, env):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def _wait_for_file(path, timeout=PATIENCE):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {path.name}")


def _wait_for_output(process, expected, timeout=PATIENCE):
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if not selector.select(max(0, deadline - time.monotonic())):
                break
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                break
            output.extend(chunk)
            text = output.decode(process.stdout.encoding or "utf-8", errors="replace")
            if expected in text:
                return text
    finally:
        selector.close()
    return output.decode(process.stdout.encoding or "utf-8", errors="replace")


def test_wait_for_output_reads_buffered_lines_while_process_is_running():
    child = (
        "print('fold started'); print('waiting for host check slot 1/1', flush=True); "
        f"import time; time.sleep({HOLD})"
    )
    process = subprocess.Popen([sys.executable, "-B", "-c", child], stdout=subprocess.PIPE, text=True)
    try:
        output = _wait_for_output(process, "waiting for host check slot")
        assert "waiting for host check slot" in output, output
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=PATIENCE)


def _fold_repo(tmp_path, name, command, timeout, slot_dir, slot_count=None, *, check_name="host-check",
               test_script=None):
    root = tmp_path / name
    upstream, seed, train = (root / path for path in ("up.git", "seed", "train"))
    root.mkdir()
    env = {**os.environ, "HOME": str(tmp_path), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    _run("git", "init", "-q", "--bare", "-b", "main", str(upstream), env=env)
    _run("git", "clone", "-q", str(upstream), str(seed), env=env)
    _run("git", "checkout", "-q", "-b", "main", cwd=seed, env=env)
    (seed / "README.md").write_text("base\n")
    _run("git", "add", "-A", cwd=seed, env=env)
    _run("git", "commit", "-q", "-m", "base", cwd=seed, env=env)
    _run("git", "push", "-q", "origin", "main", cwd=seed, env=env)
    (seed / "change.py").write_text("value = 1\n")
    _run("git", "add", "-A", cwd=seed, env=env)
    _run("git", "commit", "-q", "-m", "change", cwd=seed, env=env)
    _run("git", "push", "-q", "origin", "HEAD:refs/heads/issue-496", cwd=seed, env=env)
    head = _run("git", "rev-parse", "HEAD", cwd=seed, env=env)
    _run("git", "clone", "-q", str(upstream), str(train), env=env)

    bin_dir = root / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
    gh.chmod(0o755)
    stub = root / "pr.json"
    stub.write_text(json.dumps({"headRefName": "issue-496", "headRefOid": head, "state": "OPEN",
                                "baseRefName": "main", "closingIssuesReferences": []}))

    settings = json.loads(pathlib.Path(__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
    settings["repo"].update(slug=f"o/{name}", default_branch="main", checkout=str(train), import_guard="")
    settings["changelog"] = {"forbidden": ["CHANGELOG.md"], "fragment_dir": ""}
    # This is a generic command; the python-suite check defers source-only changes to CI.
    check_command = ["python", "-B", "{files}"] if check_name == "python-suite" else command
    settings["merge_checks"] = [{"name": check_name, "match": ["*.py"], "cmd": check_command,
                                 "timeout": timeout}]
    child_env = {**env, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GH_STUB": str(stub),
                 "PR_CHAIN_CONFIG": fixture_config.make(settings), "KIT_TRAIN": str(train),
                 "KIT_REPO": f"o/{name}", "KIT_PYTHON": sys.executable,
                 "PR_CHAIN_CHECK_SLOT_DIR": str(slot_dir)}
    child_env.pop("PR_CHAIN_CHECK_SLOTS", None)
    if slot_count is not None:
        child_env["PR_CHAIN_CHECK_SLOTS"] = str(slot_count)
    if test_script is not None:  # the text of test_slot.py, or {file name: text}
        for file_name, text in (test_script if isinstance(test_script, dict) else {"test_slot.py": test_script}).items():
            (seed / file_name).write_text(text)
            _run("git", "add", file_name, cwd=seed, env=env)
        _run("git", "commit", "-q", "-m", "changed test", cwd=seed, env=env)
        _run("git", "push", "-q", "origin", "HEAD:refs/heads/issue-496", cwd=seed, env=env)
        head = _run("git", "rev-parse", "HEAD", cwd=seed, env=env)
        stub.write_text(json.dumps({"headRefName": "issue-496", "headRefOid": head, "state": "OPEN",
                                    "baseRefName": "main", "closingIssuesReferences": []}))
    return [sys.executable, "-B", str(pathlib.Path(__file__).resolve().parents[2] / "agent-kit/land/fold.py"),
            "496"], child_env


def test_host_check_slots_serialize_folds_and_release_after_holder_dies(tmp_path):
    lock_dir = tmp_path / "slots"
    events = tmp_path / "events"
    holder_started = tmp_path / "holder-started"
    release = tmp_path / "release-holder"
    holder_script = (
        "import pathlib,sys,time; events,started,release=map(pathlib.Path,sys.argv[1:4]); "
        "events.open('a').write('a:start\\n'); started.write_text('ready'); "
        f"deadline=time.monotonic()+{HOLD}; "
        "exec(\"while not release.exists():\\n if time.monotonic()>deadline: raise SystemExit(21)\\n time.sleep(.01)\"); "
        "events.open('a').write('a:end\\n')"
    )
    waiter_script = (
        "import pathlib,sys,time; events=pathlib.Path(sys.argv[1]); "
        "events.open('a').write('b:start\\n'); time.sleep(.05); events.open('a').write('b:end\\n')"
    )
    holder_command = ["python", "-c", holder_script, str(events), str(holder_started), str(release)]
    waiter_command = ["python", "-c", waiter_script, str(events)]
    holder_argv, holder_env = _fold_repo(tmp_path, "repo-a", holder_command, HOLD, lock_dir)
    waiter_argv, waiter_env = _fold_repo(tmp_path, "repo-b", waiter_command, CHECK_LIMIT, lock_dir)

    holder = subprocess.Popen(holder_argv, env=holder_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True)
    waiter = None
    try:
        _wait_for_file(holder_started)
        waiter = subprocess.Popen(waiter_argv, env=waiter_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        wait_output = _wait_for_output(waiter, "waiting for host check slot")
        assert "waiting for host check slot" in wait_output, wait_output
        assert "1/1" in wait_output, wait_output
        time.sleep(CHECK_LIMIT + .2)
        release.write_text("go")
        holder_out, holder_err = holder.communicate(timeout=PATIENCE)
        waiter_out, waiter_err = waiter.communicate(timeout=PATIENCE)
        assert holder.returncode == 0, holder_out + holder_err
        assert waiter.returncode == 0, wait_output + waiter_out + waiter_err
        assert events.read_text().splitlines() == ["a:start", "a:end", "b:start", "b:end"]

        events.write_text("")
        holder_started.unlink()
        release.unlink()
        holder = subprocess.Popen(holder_argv, env=holder_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        _wait_for_file(holder_started)
        waiter = subprocess.Popen(waiter_argv, env=waiter_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        wait_output = _wait_for_output(waiter, "waiting for host check slot")
        assert "waiting for host check slot" in wait_output, wait_output
        os.killpg(holder.pid, signal.SIGKILL)
        holder.wait(timeout=PATIENCE)
        waiter_out, waiter_err = waiter.communicate(timeout=PATIENCE)
        assert waiter.returncode == 0, wait_output + waiter_out + waiter_err
        assert events.read_text().splitlines() == ["a:start", "b:start", "b:end"]
    finally:
        for process in (holder, waiter):
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=PATIENCE)


def test_check_child_keeps_host_slot_after_fold_process_dies(tmp_path):
    lock_dir = tmp_path / "slots"
    events = tmp_path / "events"
    release = tmp_path / "release-holder"
    slow_script = (
        "import pathlib,sys,time; events,release=map(pathlib.Path,sys.argv[1:3]); "
        "events.open('a').write('a:start\\n'); "
        f"deadline=time.monotonic()+{HOLD}; "
        "exec(\"while not release.exists():\\n if time.monotonic()>deadline: raise SystemExit(21)\\n time.sleep(.01)\"); "
        "events.open('a').write('a:end\\n')"
    )
    fast_script = (
        "import pathlib,sys,time; events=pathlib.Path(sys.argv[1]); "
        "events.open('a').write('b:start\\n'); time.sleep(.05); events.open('a').write('b:end\\n')"
    )
    holder_argv, holder_env = _fold_repo(tmp_path, "repo-a", ["python", "-c", slow_script, str(events), str(release)],
                                          HOLD, lock_dir)
    waiter_argv, waiter_env = _fold_repo(tmp_path, "repo-b", ["python", "-c", fast_script, str(events)],
                                          PATIENCE, lock_dir)
    holder = subprocess.Popen(holder_argv, env=holder_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True)
    waiter = None
    try:
        deadline = time.monotonic() + PATIENCE
        while not events.exists() or "a:start" not in events.read_text().splitlines():
            assert time.monotonic() < deadline, "first check did not start"
            time.sleep(.01)
        os.kill(holder.pid, signal.SIGKILL)
        holder_out, holder_err = holder.communicate(timeout=PATIENCE)
        assert holder.returncode == -signal.SIGKILL, holder_out + holder_err

        waiter = subprocess.Popen(waiter_argv, env=waiter_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        wait_output = _wait_for_output(waiter, "waiting for host check slot")
        assert "waiting for host check slot" in wait_output, wait_output
        time.sleep(.25)
        assert events.read_text().splitlines() == ["a:start"], events.read_text()
        release.write_text("go")

        expected = ["a:start", "a:end", "b:start", "b:end"]
        deadline = time.monotonic() + PATIENCE
        while time.monotonic() < deadline and events.read_text().splitlines() != expected:
            time.sleep(.01)
        assert events.read_text().splitlines() == expected
        waiter_out, waiter_err = waiter.communicate(timeout=PATIENCE)
        assert waiter.returncode == 0, wait_output + waiter_out + waiter_err
    finally:
        for process in (holder, waiter):
            if process is not None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if process.poll() is None:
                    process.wait(timeout=PATIENCE)


def test_configured_host_check_slot_count_allows_parallel_checks(tmp_path):
    lock_dir = tmp_path / "slots"
    events = tmp_path / "events"
    holder_started = tmp_path / "holder-started"
    release = tmp_path / "release-holder"
    holder_script = (
        "import pathlib,sys,time; events,started,release=map(pathlib.Path,sys.argv[1:4]); "
        "events.open('a').write('a:start\\n'); started.write_text('ready'); "
        f"deadline=time.monotonic()+{HOLD}; "
        "exec(\"while not release.exists():\\n if time.monotonic()>deadline: raise SystemExit(21)\\n time.sleep(.01)\"); "
        "events.open('a').write('a:end\\n')"
    )
    waiter_script = (
        "import pathlib,sys,time; events=pathlib.Path(sys.argv[1]); "
        "events.open('a').write('b:start\\n'); time.sleep(.05); events.open('a').write('b:end\\n')"
    )
    holder_argv, holder_env = _fold_repo(
        tmp_path, "repo-a", ["python", "-c", holder_script, str(events), str(holder_started), str(release)],
        HOLD, lock_dir, slot_count=2)
    waiter_argv, waiter_env = _fold_repo(
        tmp_path, "repo-b", ["python", "-c", waiter_script, str(events)], PATIENCE, lock_dir, slot_count=2)
    holder = subprocess.Popen(holder_argv, env=holder_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True)
    waiter = None
    try:
        _wait_for_file(holder_started)
        waiter = subprocess.Popen(waiter_argv, env=waiter_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        output = _wait_for_output(waiter, "acquired host check slot 2/2")
        assert "acquired host check slot 2/2" in output, output
        _wait_for_file(events)
        deadline = time.monotonic() + PATIENCE
        while "b:end" not in events.read_text().splitlines() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "b:end" in events.read_text().splitlines()
        assert holder.poll() is None
        release.write_text("go")
        holder_out, holder_err = holder.communicate(timeout=PATIENCE)
        waiter_out, waiter_err = waiter.communicate(timeout=PATIENCE)
        assert holder.returncode == 0, holder_out + holder_err
        assert waiter.returncode == 0, output + waiter_out + waiter_err
        assert events.read_text().splitlines() == ["a:start", "b:start", "b:end", "a:end"]
    finally:
        for process in (holder, waiter):
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=PATIENCE)


def test_python_suite_checks_wait_for_the_host_slot_without_spending_timeout(tmp_path):
    lock_dir = tmp_path / "slots"
    events = tmp_path / "events"
    holder_started = tmp_path / "holder-started"
    release = tmp_path / "release-holder"
    holder_script = (
        f"import pathlib,time\nevents=pathlib.Path({str(events)!r})\n"
        f"started=pathlib.Path({str(holder_started)!r})\nrelease=pathlib.Path({str(release)!r})\n"
        "events.open('a').write('a:start\\n')\nstarted.write_text('ready')\n"
        f"deadline=time.monotonic()+{HOLD}\nwhile not release.exists():\n"
        "    if time.monotonic()>deadline: raise SystemExit(21)\n    time.sleep(.01)\n"
        "events.open('a').write('a:end\\n')\n"
    )
    waiter_script = (
        f"import pathlib,time\nevents=pathlib.Path({str(events)!r})\n"
        "events.open('a').write('b:start\\n')\ntime.sleep(.05)\n"
        "events.open('a').write('b:end\\n')\n"
    )
    holder_argv, holder_env = _fold_repo(
        tmp_path, "repo-a", [], HOLD, lock_dir, check_name="python-suite", test_script=holder_script)
    waiter_argv, waiter_env = _fold_repo(
        tmp_path, "repo-b", [], CHECK_LIMIT, lock_dir, check_name="python-suite", test_script=waiter_script)

    holder = subprocess.Popen(holder_argv, env=holder_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True)
    waiter = None
    try:
        _wait_for_file(holder_started)
        waiter = subprocess.Popen(waiter_argv, env=waiter_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True)
        wait_output = _wait_for_output(waiter, "waiting for host check slot")
        assert "waiting for host check slot" in wait_output, wait_output
        assert "1/1" in wait_output, wait_output
        time.sleep(CHECK_LIMIT + .2)
        release.write_text("go")
        holder_out, holder_err = holder.communicate(timeout=PATIENCE)
        waiter_out, waiter_err = waiter.communicate(timeout=PATIENCE)
        assert holder.returncode == 0, holder_out + holder_err
        assert waiter.returncode == 0, wait_output + waiter_out + waiter_err
        assert "fold-flake" not in waiter_out, waiter_out  # a wait that counts against the limit passes only when repeated
        assert events.read_text().splitlines() == ["a:start", "a:end", "b:start", "b:end"]
    finally:
        release.write_text("go")
        for process in (holder, waiter):
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=PATIENCE)
