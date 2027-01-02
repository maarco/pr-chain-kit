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
            fcntl.flock(lock, fcntl.LOCK_EX)
            _write(pc, key, event, reason, report, echo)
    except Exception:  # noqa: BLE001, S110 -- a log line never stops or changes a run
        pass


def closed(pc, number, reason):
    """A parked PR turned out merged or closed: it gave its place back, when this host's own count says it kept one."""
    key = _name("pr", number)
    last, logged_held, _, _ = _state_from_log(pc.WORK / "places.log")
    if key in last and key in logged_held:
        why = logged_held[key]
    elif key in last and last[key][0] in (GAVE_BACK, PARKED_FREE):
        return
    else:
        try:
            why = json.loads((pc.WORK / "places-state.json").read_text())["held"].get(key)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
    if why and why != WORKING:
        note(pc, "pr", number, GAVE_BACK, reason)


def _state_from_log(log_path, initial=None):
    """Recover confirmed state from log events after the sidecar's last event."""
    if initial is None:
        last, held, limit, known = {}, {}, None, True
        state_last = {}
        state_held = {}
        matched = {}
    else:
        state_last = dict(initial["last"])
        state_held = initial["held"]
        last = dict(state_last)
        held = dict(state_held) if isinstance(state_held, dict) else None
        limit = initial["limit"]
        known = held is not None
        matched = {}
    try:
        lines = log_path.read_text().splitlines()
    except FileNotFoundError:
        if initial is not None:
            return last, held, limit, known
        return {}, {}, None, False
    except (OSError, UnicodeError):
        return last, None, limit, False

    entries = []
    log_keys = set()
    for index, previous in enumerate(lines):
        _, separator, rest = previous.partition(" | ")
        key, separator, rest = rest.partition(" | ")
        event, separator, detail = rest.partition(" | ")
        if not separator:
            continue
        reason, separator, metrics = detail.rpartition(" | places ")
        if not separator:
            continue
        occupancy, holder_separator, holder_names = metrics.partition(" | held by: ")
        holder_suffix = f" | held by: {holder_names}" if holder_separator else ""
        entry = (index, key, event, reason, occupancy, holder_separator, holder_names, holder_suffix)
        entries.append(entry)
        log_keys.add(key)
        if initial is not None and state_last.get(key) == [event, reason + holder_suffix]:
            matched[key] = index

    if initial is not None and any(key in log_keys and key not in matched for key in state_last):
        held = None
        known = False

    for index, key, event, reason, occupancy, holder_separator, holder_names, holder_suffix in entries:
        if initial is not None and key in state_last and (key not in matched or index <= matched[key]):
            continue
        last[key] = [event, reason + holder_suffix]
        if held is not None and event in (TOOK, TAKEN_OVER):
            held[key] = WORKING
        elif held is not None and event in (PARKED_KEEPS, STILL_HELD):
            held[key] = reason
        elif held is not None and event in (GAVE_BACK, PARKED_FREE):
            held.pop(key, None)
        if holder_separator:
            recovered = {}
            valid = True
            for holder in holder_names.split(", ") if holder_names else ():
                name, separator, why = holder.rpartition(" (")
                if not separator or not why.endswith(")"):
                    valid = False
                    break
                recovered[name] = why[:-1]
            if valid:
                held = recovered
                known = True
            else:
                held = None
                known = False
        if " of " in occupancy:
            count, _, shown_limit = occupancy.partition(" of ")
            try:
                counted = int(count)
            except ValueError:
                known = False
            else:
                if shown_limit == "no limit":
                    limit = float("inf")
                else:
                    try:
                        limit = int(shown_limit)
                    except ValueError:
                        try:
                            limit = float(shown_limit)
                        except ValueError:
                            limit = None
                if known and counted != len(held):
                    known = False
        elif ", limit " in occupancy:
            shown_limit = occupancy.partition(", limit ")[2]
            if shown_limit == "no limit":
                limit = float("inf")
            else:
                try:
                    limit = int(shown_limit)
                except ValueError:
                    try:
                        limit = float(shown_limit)
                    except ValueError:
                        limit = None
            known = False
        else:
            held = None
            known = False
    return last, held, limit, known


def _write(pc, key, event, reason, report, echo):
    path = pc.WORK / "places-state.json"
    log_path = pc.WORK / "places.log"
    try:
        state = json.loads(path.read_text())
        last, held, limit, known = _state_from_log(log_path, state)
        if not known:
            held = None
    except (OSError, ValueError, KeyError, TypeError):
        last, held, limit, known = _state_from_log(log_path)
        if not known:
            held = None
    if report and "holders" in report:
        held = {_name(kind, number): why for kind, number, why in report["holders"]}
        limit = report["limit"]
    else:
        if report:
            limit = report.get("limit", limit)
        if held is not None:
            if event in (GAVE_BACK, PARKED_FREE):
                held.pop(key, None)
            elif event in (PARKED_KEEPS, STILL_HELD):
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
