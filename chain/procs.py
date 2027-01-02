"""Process helpers: the working folder of every process (/proc on Linux, lsof elsewhere) and process-group signals."""
import os
import shutil
import subprocess
import time
from pathlib import Path


def proc_cwds(own_only=False):
    """{pid: cwd}. own_only keeps this user's processes. Raises RuntimeError when the cwds cannot be read at all."""
    if Path("/proc/self/cwd").exists():
        out = {}
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                if own_only and d.stat().st_uid != os.getuid():
                    continue
                out[int(d.name)] = os.readlink(d / "cwd")
            except OSError:  # gone meanwhile, or another user's
                continue
        return out
    lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if Path("/usr/sbin/lsof").exists() else None)
    if not lsof:
        raise RuntimeError("neither /proc nor lsof is available to read process working folders")
    cmd = [lsof, "-a", "-d", "cwd", "-Fpn"] + (["-u", str(os.getuid())] if own_only else ["-c", ""])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("lsof timed out") from e
    if r.returncode and not r.stdout:
        raise RuntimeError(f"lsof failed: {r.stderr.strip()[:150]}")
    out, pid = {}, None
    for ln in r.stdout.splitlines():
        if ln.startswith("p"):
            pid = int(ln[1:])
        elif ln.startswith("n") and pid:
            out[pid] = ln[1:]
    return out


def pid_alive(pid):
    """Return whether pid belongs to a live process, treating unreaped exits as dead."""
    if isinstance(pid, str):
        if not pid.isascii() or not pid.isdecimal():
            return False
        try:
            pid = int(pid)
        except ValueError:
            return False
    elif isinstance(pid, bool) or not isinstance(pid, int):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OverflowError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        stat = ""
    fields = stat.rpartition(")")[2].split()
    if fields:
        return fields[0] != "Z"
    try:
        result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return True
    status = result.stdout.strip()
    if result.returncode and not status:
        return False
    return not status.startswith("Z")


def git_fetch(start):
    """Run start(), a `git fetch`; again at most twice while git refuses a ref that another run is writing (#1310).

    All runs of a repository fetch into one checkout. Git lets one of two fetches move a ref and refuses the other, although
    nothing is wrong with the network or the branch. Every other answer is returned as it is."""
    result = start()
    for _ in range(2):
        if not result.returncode or "cannot lock ref" not in (result.stderr or ""):
            break
        time.sleep(1)  # the other run still holds the ref's lock for a moment
        result = start()
    return result


def kill_group(pgid, sig):
    """Send sig to process group pgid. True when it was sent, False when the group is already gone.

    macOS raises PermissionError (EPERM) when the group's only member is an exited leader nobody has reaped yet;
    Linux succeeds there. So on macOS EPERM counts as gone. On Linux EPERM is a real permission problem and is raised."""
    import sys  # read at call time, so a test can stand in another platform
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        if sys.platform == "darwin":
            return False
        raise
