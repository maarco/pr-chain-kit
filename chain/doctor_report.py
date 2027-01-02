"""Shared freshness rules for the board's read-only doctor report."""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

from recovery import process_start

REFRESH_INTERVAL_SECONDS = 300
REFRESH_STATUS_NAME = "doctor-refresh.json"


def snapshot_mtime(work: Path) -> float:
    try:
        return (work / "doctor.json").stat().st_mtime
    except OSError:
        return 0.0


def snapshot_age(work: Path, now: float | None = None) -> int | None:
    stamp = snapshot_mtime(work)
    if not stamp:
        return None
    return max(0, int((time.time() if now is None else now) - stamp))


def refresh_status(work: Path) -> dict:
    try:
        data = json.loads((work / REFRESH_STATUS_NAME).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def last_attempt(work: Path) -> float:
    status = refresh_status(work)
    latest = 0.0
    for value in (status.get("attempted_at"), status.get("completed_at")):
        try:
            stamp = float(value or 0)
        except (OverflowError, TypeError, ValueError):
            continue
        if math.isfinite(stamp) and stamp > latest:
            latest = stamp
    return latest


def snapshot(work: Path, now: float | None = None) -> dict:
    try:
        data = json.loads((work / "doctor.json").read_text())
    except (OSError, ValueError):
        data = {}
    valid = isinstance(data, dict) and isinstance(data.get("rows"), list)
    rows = data.get("rows", []) if valid else []
    rows = [row for row in rows if isinstance(row, dict)]
    rows = [row for row in rows if row.get("kind") != "needs-you" or type(row.get("pr")) is int]
    age = snapshot_age(work, now) if valid else None
    return {"rows": rows, "ts": data.get("ts") if isinstance(data, dict) else None,
            "age_seconds": age, "stale": age is None or age >= REFRESH_INTERVAL_SECONDS,
            "refresh": refresh_status(work)}


def age_label(seconds: int | None) -> str:
    if seconds is None:
        return "never"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def board_snapshot(
    work: Path,
    now: float | None = None,
    open_prs: set[int] | None = None,
    open_prs_status: str = "unknown",
) -> dict:
    """Reconcile waiting-for-person rows only against a current open-PR snapshot."""
    result = snapshot(work, now)
    unverified_needs_you = open_prs is None and any(
        row.get("kind") == "needs-you" for row in result["rows"]
    )
    if open_prs is not None:
        result["rows"] = [row for row in result["rows"]
                          if row.get("kind") != "needs-you" or row.get("pr") in open_prs]
        result["open_prs_status"] = "current"
    else:
        result["rows"] = [row for row in result["rows"] if row.get("kind") != "needs-you"]
        if open_prs_status not in {"failed", "partial", "refreshing", "stale", "unavailable"}:
            open_prs_status = "unknown"
        result["open_prs_status"] = open_prs_status
    refresh = dict(result["refresh"])
    dead_running = False
    if refresh.get("status") == "running":
        pid = refresh.get("pid")
        started = refresh.get("process_start")
        alive = (type(pid) is int and pid > 1 and isinstance(started, str) and bool(started)
                 and process_start(pid) == started)
        dead_running = not alive
        if dead_running:
            refresh["status"] = "failed"
    result["refresh"] = {key: value for key, value in refresh.items() if key != "pid"}
    current = time.time() if now is None else now
    failed = dead_running or (result["refresh"].get("status") == "failed"
                              and last_attempt(work) > snapshot_mtime(work))
    retry_due = current - last_attempt(work) >= REFRESH_INTERVAL_SECONDS
    if result["stale"]:
        result["rows"] = [row for row in result["rows"] if row.get("kind") != "needs-you"]
        what = (f"Diagnostic snapshot is {age_label(result['age_seconds'])} old; waiting-for-person findings are hidden"
                if result["age_seconds"] is not None else "No diagnostic snapshot is available; waiting-for-person findings are hidden")
        action = "refresh running" if result["refresh"].get("status") == "running" else "refresh due"
        if failed:
            code = result["refresh"].get("return_code")
            retry = "retry due" if retry_due else "retry interval active"
            action = f"last refresh failed (exit {code}); {retry}" if code is not None else f"last refresh failed; {retry}"
        result["rows"].insert(0, {"kind": "diagnostics-stale", "what": what, "action": action})
    elif failed:
        age = age_label(result["age_seconds"])
        code = result["refresh"].get("return_code")
        retry = "retry due" if retry_due else "retry interval active"
        action = f"last refresh failed; {retry} (exit {code})" if code is not None else f"last refresh failed; {retry}"
        result["rows"].append({"kind": "diagnostics-refresh-failed",
                                "what": f"Last diagnostic refresh failed; snapshot is {age} old", "action": action})
    if unverified_needs_you:
        what = {
            "failed": "Open PR list refresh failed; waiting-for-person findings are unverified",
            "partial": "Open PR list is incomplete; waiting-for-person findings are unverified",
            "refreshing": "Open PR list is refreshing; waiting-for-person findings are unverified",
            "stale": "Open PR list is stale; waiting-for-person findings are unverified",
            "unavailable": "Open PR list is unavailable; waiting-for-person findings are unverified",
            "unknown": "Open PR list is unavailable; waiting-for-person findings are unverified",
        }[result["open_prs_status"]]
        action = {
            "failed": "refresh failed",
            "partial": "list incomplete",
            "refreshing": "refresh pending",
            "stale": "refresh due",
            "unavailable": "refresh unavailable",
            "unknown": "refresh status unknown",
        }[result["open_prs_status"]]
        result["rows"].append({"kind": "diagnostics-unverified", "what": what, "action": action})
    result["refresh_failed"] = failed
    return result


def refresh_due(work: Path, now: float, last_attempt: float, in_flight: bool) -> bool:
    if in_flight:
        return False
    last = last_attempt
    if snapshot(work, now)["age_seconds"] is not None:
        last = max(snapshot_mtime(work), last)
    return now - last >= REFRESH_INTERVAL_SECONDS
