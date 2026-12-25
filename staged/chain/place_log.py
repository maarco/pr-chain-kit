"""One plain line in <work>/places.log for every change of a chain place (#728).

A line is written only when what happened or the reason changed for that number. Nothing here reads GitHub or the shared
git state: the count of places comes from the last reservation this host made, plus its own changes since. No failure
leaves this module.
"""
import fcntl
import json
import time

TOOK = "took a place"
GAVE_BACK = "gave its place back"
PARKED_KEEPS = "parked and keeps its place"
PARKED_FREE = "parked and gave its place back"
TAKEN_OVER = "taken over from a dead run"
REFUSED = "could not start"
NOT_TRIED = "not tried by the retry pass"
STILL_HELD = "still holds its place"
UNCONFIRMED = "place outcome unconfirmed"
WORKING = "being worked on"  # why a place is held while a run works on the number

ENDED = {
    "MERGED": "the pull request was merged", "CLOSED": "it was closed", "AWAIT-HUMAN": "waiting for a person to approve",
    "WAITING-CI": "waiting for CI checks", "WAITING-PR": "waiting for another pull request",
    "NEEDS-PERSON": "a person has to decide", "POLICY-HOLD": "held by a repository rule", "STUCK": "the chain got stuck",
    "READY": "ready to merge", "BATCH-READY": "waiting to be merged in a batch", "RESTING": "resting before another try",
    "LAND-STOPPED": "the merge was stopped", "RECOVERY-RETRY": "the run stopped early and will be retried",
    "BUILD-ERROR": "the build hit an error and waits to retry", "BUILD-FAILED": "the build failed",
}


def ended(status, why):
    """A run's end status in plain words, with the run's own reason after it."""
    text = ENDED.get(status, "the run ended")
    return f"{text}: {why}" if why and why != status else text


def _name(kind, number):
    if number is None:
        return "all waiting PRs"  # a pass that looked at none cannot name them
    return f"{'issue' if kind == 'issue' else 'PR'} #{number}"


def note(pc, kind, number, event, reason, *, report=None, echo=True):
    """Record that `kind` #`number` did `event`, because of `reason`. `report` is what a reservation just counted.
    `echo=False` leaves the run's own output alone, for a caller that already printed the reason."""
    try:
        if getattr(pc, "DRY", False):
            return
        reason = " ".join(str(reason).split())[:240]
        key = _name(kind, number)
        with open(pc.WORK / "places.lock", "a") as lock:
            for attempt in range(20):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if attempt == 19:
                        return
                    time.sleep(0.01)
            _write(pc, key, event, reason, report, echo)
    except Exception:  # noqa: BLE001, S110 -- a log line never stops or changes a run
        pass


def closed(pc, number, reason):
    """A parked PR turned out merged or closed: it gave its place back, when this host's own count says it kept one."""
    try:
        why = json.loads((pc.WORK / "places-state.json").read_text())["held"].get(_name("pr", number))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    if why and why != WORKING:
        note(pc, "pr", number, GAVE_BACK, reason)


def _write(pc, key, event, reason, report, echo):
    path = pc.WORK / "places-state.json"
    try:
        state = json.loads(path.read_text())
        last, held, limit = dict(state["last"]), state["held"], state["limit"]
    except (OSError, ValueError, KeyError, TypeError):
        last, held, limit = {}, None, None
    if report and "holders" in report:
        held = {_name(kind, number): why for kind, number, why in report["holders"]}
        limit = report["limit"]
    else:
        if report:
            limit = report.get("limit", limit)
        if held is None and event in (TOOK, TAKEN_OVER):
            held = {}
        if held is not None:
            if event in (GAVE_BACK, PARKED_FREE):
                held.pop(key, None)
            elif event in (PARKED_KEEPS, STILL_HELD, UNCONFIRMED):
                held[key] = reason
            elif event in (TOOK, TAKEN_OVER):
                held[key] = WORKING
    if limit is None:
        limit = getattr(pc, "LIM", {}).get("prs_at_once")
    # A full house names its holders; other holders are another reason.
    holders = ""
    if report and report.get("full"):
        holders = " | held by: " + ", ".join(f"{name} ({why})" for name, why in sorted(held.items()))
    changed = last.get(key) != [event, reason + holders]
    last[key] = [event, reason + holders]
    if changed:
        shown = "no limit" if limit in (None, -1, float("inf")) else limit
        places = f"places {'not counted yet,' if held is None else len(held)} {'limit' if held is None else 'of'} {shown}"
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {key} | {event} | {reason} | {places}{holders}"
        log_path = pc.WORK / "places.log"
        already_logged = False
        try:
            with open(log_path) as fh:
                for previous in reversed(fh.read().splitlines()):
                    _, separator, rest = previous.partition(" | ")
                    previous_key, separator, detail = rest.partition(" | ")
                    if separator and previous_key == key:
                        prefix = f"{event} | {reason} | "
                        if detail.startswith(prefix):
                            payload = detail[len(prefix):]
                            already_logged = payload.endswith(holders) if holders else " | held by:" not in payload
                        break
        except OSError:
            pass
        if not already_logged:
            with open(log_path, "a") as fh:
                fh.write(line + "\n")
            if echo:
                pc.log(line.split(" | ", 1)[1])
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"last": last, "held": held, "limit": -1 if limit == float("inf") else limit}))
    temporary.replace(path)
