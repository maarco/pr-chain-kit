"""Local board visibility for verified shared workflow runs."""
import json
import os
import socket
import time
import uuid
from contextlib import suppress
from pathlib import Path

from atomic import write_json_atomic
from recovery import process_start


def host_session():
    host = socket.gethostname()
    try:
        return f"{host}:{Path('/proc/sys/kernel/random/boot_id').read_text().strip()}"
    except OSError:
        return host  # macOS process start timestamps already include the date


class Activity:
    def __init__(self, work):
        self.path = work / "active-runs" / f"{uuid.uuid4().hex}.json" if work is not None else None
        self.record = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.clear()

    def clear(self):
        if self.path is not None and self.record is not None:
            with suppress(OSError):
                self.path.unlink(missing_ok=True)
        self.record = None

    def update(self, owner, node):
        if self.path is None or owner is None or owner.kind not in ("issue", "pr"):
            self.clear()
            return
        if self.record is None or self.record["generation"] != owner.generation:
            pid = os.getpid()
            run_log = self.path.parent.parent / "logs" / f"run-{owner.number}.log"
            try:
                log_offset = run_log.stat().st_size
            except OSError:
                log_offset = 0
            record = {
                "kind": owner.kind, "number": owner.number, "generation": owner.generation,
                "started": time.time(), "host": host_session(),
                "pid": pid, "process_start": process_start(pid), "log_offset": log_offset,
            }
        else:
            record = self.record.copy()
        record["node"] = node
        if record != self.record:
            try:
                self.path.parent.mkdir(exist_ok=True)
                write_json_atomic(self.path, record)
            except OSError:
                return  # board visibility cannot decide claim ownership
            self.record = record


def live_runs(work):
    host = host_session()
    for path in (work / "active-runs").glob("*.json"):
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
        except (OSError, ValueError):
            continue
