"""Estimate issue batch spend from recorded local agent runs."""
import json
import math
from pathlib import Path

MIN_SAMPLES = 3
EFFORT_SCALE = {"low": 0.75, "medium": 1.0, "high": 1.5}
STAGES = ("build", "review", "fix", "gate")


def usable_metric(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def samples(ledger, models):
    found = {role: [] for role in STAGES}
    try:
        lines = Path(ledger).read_text(errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        if row.get("stage") != "agent" or row.get("sandbox_error") or not isinstance(role, str) or role not in found:
            continue
        model = str(row.get("model") or "")
        if models.get(role) and model != models[role]:
            continue
        found[role].append(row)
    return found


def metric_range(rows, key, scale, factor):
    values = [row.get(key) for row in rows]
    values = [v for v in values if usable_metric(v)]
    if len(values) < MIN_SAMPLES:
        return None
    multiplier = 100 if key == "cost" else 1
    low = min(values) * scale * factor * multiplier
    high = max(values) * scale * factor * multiplier
    if not math.isfinite(low) or not math.isfinite(high):
        return None
    if key == "cost":
        return (math.floor(low) / 100, math.ceil(high) / 100)
    return (math.floor(low), math.ceil(high))


def estimate(issue_numbers, ledger, models, effort="medium", parallelism=1, review_rounds=2):
    if not issue_numbers or any(type(n) is not int or n <= 0 for n in issue_numbers):
        raise ValueError("provide one or more positive issue numbers")
    issue_numbers = list(dict.fromkeys(issue_numbers))
    if effort not in EFFORT_SCALE:
        raise ValueError("effort must be low, medium, or high")
    if type(parallelism) is not int or not 1 <= parallelism <= 100:
        raise ValueError("parallelism must be between 1 and 100")
    if type(review_rounds) is not int or not 1 <= review_rounds <= 20:
        raise ValueError("review rounds must be between 1 and 20")

    runs = samples(ledger, models)
    per_issue = {"build": 1, "review": review_rounds, "fix": max(review_rounds - 1, 0), "gate": 1}
    factors = {role: count * len(issue_numbers) for role, count in per_issue.items()}
    scale = EFFORT_SCALE[effort]
    totals = {}
    for key in ("tokens", "cost", "secs"):
        low = high = 0
        unknown = []
        for role, factor in factors.items():
            if not factor:
                continue
            values = metric_range(runs[role], key, scale, factor)
            if values is None:
                unknown.append(role)
            else:
                low += values[0]
                high += values[1]
        totals[key] = None if unknown else (low, high)

    # Independent batches overlap in wall time up to the requested concurrency.
    if totals["secs"] is not None:
        batches = math.ceil(len(issue_numbers) / parallelism)
        per_issue_secs = totals["secs"]
        totals["secs"] = (math.ceil(per_issue_secs[0] / len(issue_numbers) * batches),
                           math.ceil(per_issue_secs[1] / len(issue_numbers) * batches))
    return {"issues": issue_numbers, "effort": effort, "parallelism": parallelism, "review_rounds": review_rounds,
            "samples": runs, "totals": totals, "factors": factors}


def render(result, models):
    def span(values, unit="", decimals=0):
        if values is None:
            return "unknown"
        if decimals:
            return f"{values[0]:,.{decimals}f}–{values[1]:,.{decimals}f}{unit}"
        return f"{values[0]:,}–{values[1]:,}{unit}"

    lines = ["Issues: " + ", ".join(f"#{n}" for n in result["issues"]),
             f"Choices: effort={result['effort']}, parallelism={result['parallelism']}, review rounds={result['review_rounds']}",
             f"Tokens: {span(result['totals']['tokens'])}", f"Dollars: {span(result['totals']['cost'], ' USD', 2)}",
             f"Time: {span(None if result['totals']['secs'] is None else tuple(math.ceil(x / 60) for x in result['totals']['secs']), ' minutes')}",
             "Recorded sample support:"]
    for role, rows in result["samples"].items():
        selected = models.get(role) or "any model"
        support = ", ".join(f"{label}={sum(usable_metric(row.get(key)) for row in rows)}"
                             for label, key in (("tokens", "tokens"), ("dollars", "cost"), ("time", "secs")))
        enough = all(sum(usable_metric(row.get(key)) for row in rows) >= MIN_SAMPLES
                     for key in ("tokens", "cost", "secs"))
        if enough:
            lines.append(f"  {selected} ({len(rows)} runs); {role}: {len(rows)} runs ({support})")
        else:
            lines.append(f"  {role}: unknown ({len(rows)} runs; {support}; need {MIN_SAMPLES} per metric), {selected}")
    lines.extend(("Estimate method: each issue uses one build, the selected number of reviews, one fix per earlier review, and one gate.",
                  "Low/high use the smallest/largest recorded run for each stage; effort scales every metric by 0.75/1.0/1.5.",
                  "Parallelism changes elapsed time only. Dollar figures are estimates, not charges."))
    return "\n".join(lines)
