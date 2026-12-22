"""Persist the identity of an agent process so an opted-in restart can reattach to its stage."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import socket
import subprocess
import time
import uuid
from pathlib import Path

from atomic import write_json_atomic

LOCK_WAIT_FALLBACK = 60.0


def instance_id() -> str:
    """Identify the local host/container without recording credentials or environment values."""
    container = ""
    try:
        container = Path("/proc/self/cgroup").read_text()[-500:]
    except OSError:
        pass
    return f"{socket.gethostname()}:{hashlib.sha256(container.encode()).hexdigest()[:16]}"


def process_start(pid: int) -> str | None:
    """Read a stable process start marker on Linux and macOS to detect pid reuse."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] in {"Z", "X"}:
            return None
        return fields[19]
    except (OSError, IndexError):
        try:
            result = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True, check=True,
                                    env={**os.environ, "TZ": "UTC", "LC_ALL": "C"})  # the same marker for every reader
            fields = result.stdout.strip().split(maxsplit=1)
            return fields[1] if len(fields) == 2 and not fields[0].startswith(("Z", "X")) else None
        except (OSError, subprocess.CalledProcessError):
            return None


def process_alive(record: dict) -> bool:
    session = record.get("agent_session") or {}
    if not isinstance(session, dict):
        return False
    pid = session.get("pid")
    if not isinstance(pid, int) or pid <= 1 or record.get("instance_id") != instance_id():
        return False
    start = process_start(pid)
    return start is not None and start == session.get("start")


def acquire_stage_lock(outdir: Path, timeout: float | None):
    """Lock a stage across controller restarts; the spawned agent inherits this descriptor."""
    lock = open(outdir / "run.lock", "a")  # noqa: SIM115 - the caller passes this descriptor to the agent process
    deadline = time.monotonic() + (timeout if timeout is not None else LOCK_WAIT_FALLBACK)
    waited = False
    while True:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock, waited
        except BlockingIOError:
            waited = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                lock.close()
                raise TimeoutError(f"timed out waiting for stage lock: {outdir}")
            time.sleep(min(0.1, remaining))


def valid_record(record: dict) -> bool:
    """Accept only records with the complete shape written by this recovery version."""
    status = record.get("status")
    fields = {"status", "attempt_id", "output_start", "instance_id", "template_version", "checkout",
              "cwd", "recreated", "updated"}
    if status in {"running", "complete"}:
        fields.add("agent_session")
    if status == "complete":
        fields.add("rc")
    if set(record) != fields:
        return False
    if (not isinstance(record.get("attempt_id"), str) or not record["attempt_id"]
            or not isinstance(record.get("instance_id"), str) or not record["instance_id"]
            or not isinstance(record.get("template_version"), str) or not record["template_version"]
            or type(record.get("output_start")) is not int or record["output_start"] < 0
            or not isinstance(record.get("cwd"), str) or not record["cwd"]
            or type(record.get("recreated")) is not bool
            or type(record.get("updated")) not in (int, float) or not math.isfinite(record["updated"])):
        return False
    checkout = record.get("checkout")
    if (not isinstance(checkout, dict) or set(checkout) != {"path", "head"}
            or not isinstance(checkout.get("path"), str) or not checkout["path"]
            or not isinstance(checkout.get("head"), str)):
        return False
    if status in {"running", "complete"}:
        session = record.get("agent_session")
        if (not isinstance(session, dict) or set(session) != {"pid", "start"}
                or type(session.get("pid")) is not int or session["pid"] <= 1
                or not isinstance(session.get("start"), str) or not session["start"]):
            return False
    return status != "complete" or type(record.get("rc")) is int


def prepare(outdir: Path, command: list[str], cwd: Path, checkout: Path, owner_waited: bool = False) -> tuple[str, dict]:
    """Return attach for a live stage, else record a fresh launch or a recreation."""
    path = outdir / "run.json"
    prior = {}
    if path.exists():
        try:
            prior = json.loads(path.read_text())
        except (OSError, ValueError):
            prior = {}
        if not isinstance(prior, dict):
            prior = {}
    status = prior.get("status")
    if not isinstance(status, str) and status is not None:
        prior = {}
        status = None
    if status in {"starting", "running", "complete"} and not valid_record(prior):
        if status in {"starting", "running"}:
            prior = {"status": "malformed", "template_version": prior.get("template_version")}
        else:
            prior = {}
    version = hashlib.sha256("\0".join(command).encode()).hexdigest()
    if prior.get("status") == "running" and prior.get("template_version") == version and process_alive(prior):
        return "attach", prior
    if prior.get("status") in ("starting", "running") and prior.get("template_version") == version:
        rc = recorded_rc(outdir, prior)
        if rc is not None:
            if rc == 0 and result_event_failed(outdir, prior.get("output_start", 0)):
                rc = 1
            prior.update(status="complete", rc=rc, updated=time.time())
            write_json_atomic(path, prior, indent=1)
            return "complete", prior
    if (prior.get("status") == "complete" and type(prior.get("rc")) is int
            and prior.get("template_version") == version
            and isinstance(prior.get("attempt_id"), str) and prior["attempt_id"]
            and type(prior.get("output_start")) is int and prior["output_start"] >= 0):
        outcome_rc = recorded_rc(outdir, prior)
        if outcome_rc is None or outcome_rc != prior["rc"]:
            prior.update(rc=outcome_rc if outcome_rc is not None else 1, updated=time.time())
        if result_event_failed(outdir, prior["output_start"]):
            prior.update(rc=1, updated=time.time())
        write_json_atomic(path, prior, indent=1)
        return "complete", prior
    recreated = prior.get("status") in ("starting", "running", "malformed")
    if recreated and prior.get("template_version") != version:
        raise RuntimeError("cannot recover stage: configured runner template changed since it started")
    worktree = cwd
    try:
        head = subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        worktree = Path(subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                                       capture_output=True, text=True, check=True).stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        try:
            head = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True,
                                 text=True, check=True).stdout.strip()
            worktree = checkout
        except (OSError, subprocess.CalledProcessError):
            head = ""
    try:
        output_start = (outdir / "out.jsonl").stat().st_size if recreated else 0
    except FileNotFoundError:
        output_start = 0
    record = {
        "status": "starting",
        "attempt_id": uuid.uuid4().hex,
        "output_start": output_start,
        "instance_id": instance_id(),
        "template_version": version,
        "checkout": {"path": str(worktree.resolve()), "head": head},
        "cwd": str(cwd.resolve()),
        "recreated": recreated,
        "updated": time.time(),
    }
    write_json_atomic(path, record, indent=1)
    return "launch", record


def started(outdir: Path, record: dict, pid: int) -> None:
    record.update(status="running", agent_session={"pid": pid, "start": process_start(pid) or "unavailable"}, updated=time.time())
    write_json_atomic(outdir / "run.json", record, indent=1)


def result_event_failed(outdir: Path, output_start: int = 0) -> bool:
    """A CLI can report an error in its result event while exiting successfully."""
    try:
        if type(output_start) is not int or output_start < 0:
            return False
        with (outdir / "out.jsonl").open("rb") as output:
            output.seek(output_start)
            lines = output.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                subtype = event.get("subtype", "")
                return event.get("is_error") is True or (isinstance(subtype, str) and subtype.startswith("error"))
    except OSError:
        pass
    return False


def recorded_rc(outdir: Path, record: dict) -> int | None:
    """Return only an exit status written for this exact agent attempt."""
    attempt = record.get("attempt_id")
    if not isinstance(attempt, str) or not attempt:
        return None
    try:
        outcome = json.loads((outdir / "exit.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(outcome, dict) or outcome.get("attempt_id") != attempt or type(outcome.get("rc")) is not int:
        return None
    return outcome["rc"]


def wait_for_agent(record: dict) -> None:
    while process_alive(record):
        time.sleep(0.1)


def finished(outdir: Path, record: dict, rc: int) -> None:
    record.update(status="complete", rc=rc, updated=time.time())
    write_json_atomic(outdir / "run.json", record, indent=1)


def result_rc(outdir: Path, output_start: int = 0) -> int:
    """Parse a legacy result event; this does not establish the process exit status."""
    try:
        if type(output_start) is not int or output_start < 0:
            return 1
        with (outdir / "out.jsonl").open("rb") as output:
            output.seek(output_start)
            lines = output.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            try:
                event = json.loads(line)
                if isinstance(event, dict) and event.get("type") == "result":
                    subtype = event.get("subtype", "")
                    if event.get("is_error") is True or (isinstance(subtype, str) and subtype.startswith("error")):
                        return 1
                    return 0
            except (TypeError, ValueError):
                continue
    except OSError:
        pass
    return 1
