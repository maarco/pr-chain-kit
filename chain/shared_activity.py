"""Local board visibility for verified shared workflow runs."""
import fcntl
import json
import os
import socket
import stat
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

from atomic import write_json_atomic
from recovery import process_start


@contextmanager
def run_lock(work, kind, number, *, allow_unlocked_read=False):
    """Yield True when locked, False when activity is readable without the lock, or None when it cannot be inspected."""
    path = work / "active-runs"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        if not path.is_dir():
            yield None
            return
    except OSError:
        if not allow_unlocked_read:
            raise
        yield None
        return
    try:
        handle = (path / f".{kind}-{number}.lock").open("a")
    except OSError:
        if not allow_unlocked_read:
            raise
        if not os.access(path, os.R_OK | os.X_OK):
            yield None
            return
        yield False
        return
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            if not allow_unlocked_read:
                raise
            if not os.access(path, os.R_OK | os.X_OK):
                yield None
                return
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def host_session():
    host = socket.gethostname()
    try:
        return f"{host}:{Path('/proc/sys/kernel/random/boot_id').read_text().strip()}"
    except OSError:
        return host  # macOS process start timestamps already include the date


# A resume pass that works on no PR locks byte <its pid> of WORK/resume-looking, and the loop gives its thread to new work
# (#953). Only a held lock says "looks": the kernel drops it with the process, so a crash or a lost file reads as working.
LOOKING = "resume-looking"
_looking_file = None  # stays open for the whole pass: closing it would drop the lock


def start_looking(work):
    """Called once, by a process that is a resume pass."""
    global _looking_file
    with suppress(OSError):
        _looking_file = (work / LOOKING).open("ab")
    looking(True)


def looking(only_looks):
    """This resume pass only looks from now on, or starts to work. Does nothing in any other process."""
    if _looking_file is None:
        return
    if only_looks:
        with suppress(OSError):  # no lock: the pass counts as working
            fcntl.lockf(_looking_file, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, os.getpid())
    else:
        fcntl.lockf(_looking_file, fcntl.LOCK_UN, 1, os.getpid())


def is_looking(work, pid):
    """True while the resume pass `pid` works on no PR. For another process than the pass itself."""
    try:
        with (work / LOOKING).open("rb") as fh:
            fcntl.lockf(fh, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, pid)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


class Activity:
    def __init__(self, work):
        self.path = work / "active-runs" / f"{uuid.uuid4().hex}.json" if work is not None else None
        self.record = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.clear()
        looking(True)

    def clear(self):
        if self.path is not None and self.record is not None:
            with suppress(OSError), run_lock(self.path.parent.parent, self.record["kind"], self.record["number"]):
                self.path.unlink(missing_ok=True)
        self.record = None

    def update(self, owner, node):
        if self.path is None or owner is None or owner.kind not in ("issue", "pr"):
            self.clear()
            return
        if self.record is None or self.record["generation"] != owner.generation:
            pid = os.getpid()
            record = {
                "kind": owner.kind, "number": owner.number, "generation": owner.generation,
                "started": time.time(), "host": host_session(),
                "pid": pid, "process_start": process_start(pid),
            }
        else:
            record = self.record.copy()
        record["node"] = node
        if record != self.record:
            try:
                with run_lock(self.path.parent.parent, owner.kind, owner.number):
                    self.path.parent.mkdir(exist_ok=True)
                    write_json_atomic(self.path, record)
            except OSError:
                raise  # don't start a stage that doctor or cleanup cannot see
            self.record = record


def live_runs(work, *, strict=False):
    activity = work / "active-runs"
    if strict:
        try:
            activity_stat = activity.stat()
        except FileNotFoundError:
            activity_stat = None
        if activity_stat is not None and not stat.S_ISDIR(activity_stat.st_mode):
            raise OSError("active-runs is not a directory")
        try:
            with os.scandir(activity) as entries:
                paths = [activity / entry.name for entry in entries if entry.name.endswith(".json")]
        except FileNotFoundError:
            paths = []
    else:
        paths = activity.glob("*.json")
    host = host_session()
    for path in paths:
        try:
            record = json.loads(path.read_text())
            if (isinstance(record, dict) and record.get("kind") in ("issue", "pr")
                    and type(record.get("number")) is int and record["number"] > 0
                    and type(record.get("started")) in (int, float)
                    and isinstance(record.get("node"), str)
                    and record.get("host") == host
                    and type(record.get("pid")) is int and record["pid"] > 1
                    and isinstance(record.get("process_start"), str)
                    and record["process_start"] == process_start(record["pid"])):
                yield record
        except (OSError, ValueError) as exc:
            if strict:
                raise OSError("could not inspect an active run") from exc
            continue
