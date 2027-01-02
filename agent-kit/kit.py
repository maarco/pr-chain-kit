"""Shared settings for agent-kit tools. Every value has an environment override and a default.

A host that runs the chain in-process does not use the environment: it calls kit.configure(cfg) once with the chain's
config.CFG, and every setting below is replaced from it. Without that call the values come from the variables, as before.

Import it from a tool in a subfolder with:

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import kit  # noqa: E402

Variables (shell tools read the same names through kit.sh):
    KIT_AGENT        name of the agent running the tool                     default: agent
    KIT_REPO         GitHub repo the PR tools act on, owner/name             default: owner/name (pr-chain sets it from pr-chain.toml)
    KIT_CHECKOUT     local checkout of that repo; its main stays read-only  default: ~/dev/repo
    KIT_WORK         where tools keep logs, state and review folders        default: ~/backups/<KIT_AGENT>-work
    KIT_TRAIN        worktree used to merge main into PR branches           default: ~/dev/repo-wt/<KIT_AGENT>-train
    KIT_PYTHON       python that has the repo's dev dependencies            default: <KIT_CHECKOUT>/.venv/bin/python
    KIT_MERGER       GitHub account that merges                             default: merger-account
    KIT_CHECKS       required checks, JSON array from pr-chain; legacy comma-separated values are accepted
    KIT_HUB_ME       hub names that count as this agent, comma separated   default: <KIT_AGENT>
    KIT_COORDINATOR  the hub's coordinator agent                            default: koordinator
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def _path(name: str, default: str | Path) -> Path:
    return Path(_env(name, str(default))).expanduser()


def _parse_checks(raw: str) -> tuple[str, ...]:
    if raw.startswith("json:"):
        try:
            parsed = json.loads(raw[5:])
        except ValueError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(check, str) for check in parsed):
            return tuple(parsed)
    return tuple(check.strip() for check in raw.split(",") if check.strip())


AGENT = _env("KIT_AGENT", "agent")
REPO = _env("KIT_REPO", "owner/name")
OWNER, NAME = REPO.split("/", 1)
CHECKOUT = _path("KIT_CHECKOUT", "~/dev/repo")
WORK = _path("KIT_WORK", f"~/backups/{AGENT}-work")
TRAIN = _path("KIT_TRAIN", f"~/wt/{AGENT}-train")
PYTHON = _path("KIT_PYTHON", CHECKOUT / ".venv/bin/python")
MERGER = _env("KIT_MERGER", "merger-account")
_checks = _env("KIT_CHECKS", "ci/tests,ci/standards-check,ci/security-scan")
CHECKS = _parse_checks(_checks)
MERGE_BOT_WAIT = float(_env("KIT_MERGE_BOT_WAIT", "0"))  # seconds a landing leaves to a merge bot; 0: there is none
HUB_ME = tuple(n.strip() for n in _env("KIT_HUB_ME", AGENT).split(",") if n.strip())
COORDINATOR = _env("KIT_COORDINATOR", "koordinator")

# GitHub treats skipped and neutral checks as passing required checks. Keep these
# result sets shared by the chain, the standalone lander, and batch landing.
PASSING_RESULTS = ("SUCCESS", "SKIPPED", "NEUTRAL")
RED_RESULTS = ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE")


def configure(cfg) -> None:
    """Replace every setting from a chain config.Cfg (its slug, checkout, work, train, python, merger, checks, agent)."""
    global AGENT, REPO, OWNER, NAME, CHECKOUT, WORK, TRAIN, PYTHON, MERGER, CHECKS, MERGE_BOT_WAIT, HUB_ME
    AGENT = cfg.agent
    REPO, OWNER, NAME = cfg.slug, cfg.owner, cfg.name
    CHECKOUT, WORK, TRAIN, PYTHON = cfg.checkout, cfg.work, cfg.train, cfg.python
    MERGER, CHECKS = cfg.merger, tuple(cfg.checks)
    MERGE_BOT_WAIT = cfg.merge_bot_wait_seconds
    HUB_ME = (AGENT,)


def _check_result(check):
    return check.get("conclusion") or check.get("state")


def _newest_checks(rollup):
    """Return the newest unambiguous row per name; None means the evidence stays pending."""
    grouped = defaultdict(list)
    for check in rollup or []:
        name = check.get("name") or check.get("context")
        if not name:
            continue
        stamp = check.get("startedAt") or check.get("createdAt")
        stamp = stamp if isinstance(stamp, str) and stamp.strip() else None
        run_id = check.get("databaseId") if check.get("__typename") == "CheckRun" else None
        grouped[name].append((run_id, stamp, _check_result(check), check))

    newest = {}
    for name, rows in grouped.items():
        by_run = defaultdict(list)
        for run_id, stamp, result, check in rows:
            by_run[run_id].append((stamp, result, check))
        outcomes = []
        for run_rows in by_run.values():
            dated = [row for row in run_rows if row[0] is not None]
            undated = [row for row in run_rows if row[0] is None]
            if dated:
                latest_stamp = max(row[0] for row in dated)
                candidates = [row for row in dated if row[0] == latest_stamp]
            else:
                candidates = []
            candidates.extend(undated)
            categories = {
                "pass" if row[1] in PASSING_RESULTS else "red" if row[1] in RED_RESULTS else "pending"
                for row in candidates
            }
            # Several equally new/undated records for the same run are safe to
            # settle only when they agree on the gate outcome. SUCCESS/NEUTRAL
            # both pass; an unordered queued attempt keeps the run pending.
            outcome = next(iter(categories)) if len(categories) == 1 else "pending"
            outcomes.append((outcome, candidates[-1][2] if outcome != "pending" else None))

        # Distinct identified check runs may be parallel jobs or checks from
        # different apps. A green run cannot hide a red run of the same name.
        red = [check for outcome, check in outcomes if outcome == "red"]
        if red:
            newest[name] = red[-1]
        elif any(outcome == "pending" for outcome, _check in outcomes):
            newest[name] = None
        else:
            passing = [check for outcome, check in outcomes if outcome == "pass"]
            newest[name] = passing[-1] if passing else None
    return newest


def check_results(rollup):
    """statusCheckRollup -> {check name: newest result}; uncertain rerun order stays PENDING."""
    return {name: _check_result(check) if check is not None else "PENDING"
            for name, check in _newest_checks(rollup).items()}


def latest_checks(rollup):
    """statusCheckRollup -> newest unambiguous check row per name, for logs and failure routing."""
    return _newest_checks(rollup)


def work(*parts: str) -> Path:
    """A path under KIT_WORK, creating KIT_WORK when it is missing."""
    WORK.mkdir(parents=True, exist_ok=True)
    return WORK.joinpath(*parts)


def gh_bin() -> str:
    """The gh to run: the chain's one resolver (config.gh_bin: [tools] gh, then PATH, then the old paths)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "chain"))
        import config
        return config.gh_bin()
    except ImportError:
        return shutil.which("gh") or "gh"


def gh_env(account: str) -> dict[str, str]:
    """os.environ plus GH_TOKEN for one logged-in gh account. Never prints the token; never runs `gh auth switch`."""
    # Not via github.run(): this local read gives the token whose account the rate-limit guard is keyed by (#353).
    token = subprocess.run([gh_bin(), "auth", "token", "--user", account], capture_output=True, text=True,
                           check=True).stdout.strip()
    return dict(os.environ, GH_TOKEN=token)
