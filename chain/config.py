"""Everything project-specific comes from one configuration folder: the config.json that $PR_CHAIN_CONFIG names
(default ~/.config/pr-chain/config/config.json, written by `pr-chain init`). The kit's pr-chain.toml is only the stock
settings a new folder starts from; it is never run.

Importing this module reads nothing: CFG starts unconfigured, with every folder pointing at os.devnull. One call fills it.
  configure_standalone()      the bin/ scripts and `pr-chain init`: the file, then KIT_* / PR_CHAIN_* variables win over it
                              (a test or an operator can override one value without editing anything).
Everything in the file is a default.

Relative paths in the file resolve against the repo root; ~ expands. The neutral pr-chain.toml ships safe
defaults for new installations.
"""
from __future__ import annotations

import atexit
import fcntl
import json
import ipaddress
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import uuid
from pathlib import Path

import shared_config
from dependencies import DEFAULT_DEP_AUTHORS, VALID_LAND_POLICIES
from mise_env import keep_mise_home

ROOT = Path(__file__).resolve().parents[1]          # the repo root: bin/, chain/, pr-chain.toml
CHAIN_DIR = ROOT / "chain"
ENV_PREFIXES = ("KIT_", "PR_CHAIN_", "GH_", "GITHUB_")  # variables a child process never inherits
UNSET = Path(os.devnull)                            # a folder nobody configured: a write there fails, it never lands somewhere real
TEMPLATE_SLUG = "owner/name"                        # the placeholder repo in the shipped pr-chain.toml: it names no real repo
SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
AGENT = "pr-chain"                                  # the agent name this kit runs as (KIT_AGENT overrides it standalone)


def user_config_path() -> Path:
    """~/.config/pr-chain/pr-chain.toml, where `pr-chain init` writes it. Read at call time, not import."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pr-chain" / "pr-chain.toml"


def user_manifest_path() -> Path:
    """~/.config/pr-chain/config/config.json, where `pr-chain init` writes the configuration. Read at call time."""
    return user_config_path().parent / "config" / "config.json"


def state_home() -> Path:
    """The default folder for work + worktrees. Read at call time, not import."""
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "pr-chain"


def _cfg_path() -> Path:
    """PR_CHAIN_CONFIG, else <kit>/pr-chain.local.toml (a clone), else ~/.config/pr-chain/config/config.json (what
    `pr-chain init` writes), else an old ~/.config/pr-chain/pr-chain.toml (converted on first start), else the template."""
    if os.environ.get("PR_CHAIN_CONFIG"):
        return Path(os.environ["PR_CHAIN_CONFIG"])
    for c in (ROOT / "pr-chain.local.toml", user_manifest_path(), user_config_path()):
        if c.exists():
            return c
    return ROOT / "pr-chain.toml"


def _p(v: str, near: Path, fallback: Path) -> Path:
    """~ expands; a relative path resolves next to the config file when it exists there, else under the fallback."""
    p = Path(v).expanduser()
    if p.is_absolute():
        return p
    return near / p if (near / p).exists() else fallback / p


# [tuning]: every count, cap, wait and time limit that flow.json [limits] does not hold. The number is written here only.
# name: (default, lowest, highest, unit, help). A float default also takes a whole number.
TUNING = {
    "auto_prs_per_pass": (1, 0, 1000, "pull requests", "pull requests one `auto` command takes (--count wins)"),
    "resume_prs_per_pass": (-1, -1, 1000, "pull requests", "parked pull requests one `resume` pass takes; -1 = every one (--count wins)"),
    "resume_processes": (2, 1, 8, "processes", "resume commands the loop runs at once; a second starts only while the first is busy"),
    "transient_retry_cap": (10, 0, 1000, "times", "temporary failures at one head that do not use a retry"),
    "rate_limit_retry_cap": (50, 0, 1000, "times", "GitHub rate limits at one head that do not use a retry"),
    "issue_reconsider_cap": (2, 0, 100, "times", "times a closed or waiting issue is reconsidered"),
    "batch_land_tries": (2, 1, 100, "tries", "failed lands of one batch commit before the batch closes"),
    "batch_red_cap": (2, 1, 100, "batches", "red batches of one for one head before the pull request rests"),
    "batch_strike_cap": (2, 1, 100, "closes", "repeating batch closes at one head before the pull request rests"),
    "fix_agents_estimate": (4, 1, 1000, "agents", "fix agents the merge-flow estimate assumes"),
    "ci_minutes_estimate": (7.2, 0, 10000, "minutes", "one CI run, for the merge-flow estimate"),
    "fix_minutes_estimate": (8.4, 0, 10000, "minutes", "one fix agent run, for the merge-flow estimate"),
    "open_pr_scan_limit": (1000, 1, 100000, "pull requests", "open pull requests the merge-flow view reads"),
    "batch_pr_scan_limit": (500, 1, 100000, "pull requests", "open pull requests a batch landing reads"),
    "ready_pr_scan_limit": (200, 1, 100000, "pull requests", "open pull requests the repair pass reads"),
    "pick_pr_scan_limit": (100, 1, 100000, "pull requests", "open pull requests `pick` reads"),
    "pick_issue_scan_limit": (500, 1, 100000, "issues", "open issues `pick` reads"),
    "open_issue_scan_limit": (400, 1, 100000, "issues", "issues the scout and duplicate checks read"),
    "link_scan_max_pages": (20, 1, 1000, "pages", "pages of 100 read for pull request to issue links"),
    "hot_file_commits": (8, 1, 100000, "commits", "a file in more commits than this links no follow-up fix"),
    "followup_days": (14, 1, 3650, "days", "a fix on main this soon after a merge counts as a follow-up"),
    "finding_history_limit": (15, 1, 1000, "findings", "earlier findings given to an agent"),
    "repeated_findings_limit": (5, 1, 1000, "findings", "repeated findings given to an agent"),
    "error_tail_chars": (3000, 100, 1000000, "characters", "end of a failed check's output that is kept"),
    "build_rest_max_hours": (8, 1, 720, "hours", "longest rest after repeated build failures of one issue"),
    "gh_retry_first_wait_seconds": (10, 0, 3600, "seconds", "wait before the second try of a failed GitHub read"),
    "gh_retry_second_wait_seconds": (30, 0, 3600, "seconds", "wait before the third try of a failed GitHub read"),
    "git_retry_first_wait_seconds": (1, 0, 3600, "seconds", "wait before the second try of a failed remote git read or push"),
    "git_retry_second_wait_seconds": (3, 0, 3600, "seconds", "wait before the third try of a failed remote git read or push"),
    "timeline_retry_hours": (24, 1, 8760, "hours", "age at which a comment or issue post GitHub never confirmed is sent again"),
    "gh_list_cache_seconds": (60, 0, 3600, "seconds", "how long a list of pull requests or issues is shared"),
    "gh_read_cache_seconds": (15, 0, 3600, "seconds", "how long one GitHub read is reused"),
    "gh_links_cache_seconds": (600, 0, 86400, "seconds", "how long issue links and merge-flow reviews are reused"),
    "gh_merge_state_cache_seconds": (120, 0, 3600, "seconds", "how long a pull request's merge state is reused"),
    "gh_unknown_merge_retry_seconds": (30, 0, 3600, "seconds", "age at which an unknown merge state is read again"),
    "build_error_cooldown_seconds": (900, 0, 604800, "seconds", "rest after a build error before the issue is tried again"),
    "legacy_reconsider_window_seconds": (86400, 0, 31536000, "seconds", "age window for reconsidering issues saved by an old version"),
    "ci_rerun_wait_seconds": (90, 0, 3600, "seconds", "wait after a CI rerun before the checks are read"),
    "ci_poll_seconds": (60, 1, 3600, "seconds", "gap between CI status reads"),
    "ci_wait_minutes": (45, 1, 1440, "minutes", "longest wait for CI to finish"),
    "loop_idle_seconds": (20, 1, 3600, "seconds", "loop pause when nothing is free"),
    "loop_busy_wait_seconds": (10, 1, 3600, "seconds", "loop pause while chains are running"),
    "resume_gap_seconds": (180, 0, 86400, "seconds", "shortest gap between two resume starts"),
    "batch_gap_seconds": (180, 1, 86400, "seconds", "gap between two batch steps inside one long resume pass"),
    "slot_backoff_first_seconds": (30, 0, 86400, "seconds", "first wait of a loop slot that ends with no result twice; it doubles"),
    "slot_backoff_max_seconds": (600, 0, 86400, "seconds", "longest such wait"),
    "janitor_interval_seconds": (3600, 0, 604800, "seconds", "gap between worktree clean-ups"),
    "quiet_stage_minutes": (45, 1, 10080, "minutes", "a running stage this long without change is reported"),
    "lane_status_fresh_hours": (3, 0, 8760, "hours", "a lane STATUS.md younger than this keeps its pull request off-limits"),
    "stale_work_hours": (24, 1, 8760, "hours", "an abandoned worker folder this old is removed"),
    "github_secondary_first_wait_seconds": (60, 1, 86400, "seconds", "first block after a secondary rate limit with no Retry-After"),
    "github_secondary_max_wait_seconds": (900, 1, 86400, "seconds", "longest such block"),
    "github_min_block_seconds": (60, 1, 86400, "seconds", "shortest GitHub block"),
    "github_corrupt_block_seconds": (60, 1, 86400, "seconds", "block used when the saved block cannot be read"),
    "github_low_water_fraction": (0.10, 0, 1, "fraction", "share of the GitHub budget below which the chain slows down"),
    "label_retry_seconds": (3600, 1, 604800, "seconds", "gap before a label that did not show is sent again"),
    "lock_wait_seconds": (60.0, 0, 86400, "seconds", "wait for a recovery lock when no other limit applies"),
    "heartbeat_retry_seconds": (30.0, 1, 3600, "seconds", "gap before a failed heartbeat is tried again"),
    "ownership_wait_seconds": (60.0, 1, 60, "seconds", "longest wait for an ownership heartbeat or in-flight provider write"),
    "pending_effect_poll_seconds": (1, 0.01, 60, "seconds", "gap between reads while waiting for an owned provider write"),
    "environment_refresh_seconds": (900, 1, 604800, "seconds", "gap between environment registry refreshes"),
    "environment_stale_seconds": (2700, 1, 604800, "seconds", "age at which an environment counts as gone"),
    "board_cache_seconds": (60, 0, 3600, "seconds", "how long the board reuses diffs, counts and price data"),
    "board_detail_cache_seconds": (45, 0, 3600, "seconds", "how long the board reuses one pull request or issue detail read"),
    "board_list_cache_seconds": (90, 0, 3600, "seconds", "how long the board reuses issue lists and related pull request reads"),
    "board_spend_cache_seconds": (600, 0, 86400, "seconds", "how long the board reuses spend indexes and budget preview issues"),
    "board_table_cache_seconds": (5, 0, 3600, "seconds", "how long the board reuses its main table"),
    "board_pick_cache_seconds": (180, 0, 3600, "seconds", "how long the board reuses the pick list"),
    "board_stale_max_seconds": (600, 0, 86400, "seconds", "oldest saved GitHub answer the board shows first"),
    "board_settled_checks_cache_seconds": (600, 0, 86400, "seconds", "how long the board reuses finished check results"),
    "price_table_max_age_seconds": (86400, 60, 2592000, "seconds", "age at which the board refreshes model prices"),
    "price_table_retry_seconds": (3600, 60, 604800, "seconds", "gap between price refresh tries"),
    "price_age_warning_days": (30, 1, 3650, "days", "age at which the board warns that prices are old"),
    "git_timeout_seconds": (60, 1, 86400, "seconds", "time limit for local git commands that do not set their own"),
    "git_push_timeout_seconds": (300, 1, 86400, "seconds", "time limit for a git push"),
    "command_timeout_seconds": (300, 1, 86400, "seconds", "time limit for a command with no limit of its own"),
    "gh_call_timeout_seconds": (300, 1, 86400, "seconds", "time limit for a GitHub call with no limit of its own"),
    "gh_quick_timeout_seconds": (30, 1, 86400, "seconds", "time limit for a small GitHub call"),
    "gh_auth_timeout_seconds": (20, 1, 86400, "seconds", "time limit for reading the GitHub token and permissions"),
    "gh_api_timeout_seconds": (60, 1, 86400, "seconds", "time limit for a single GitHub API read"),
    "gh_diff_timeout_seconds": (90, 1, 86400, "seconds", "time limit for the board reading a diff"),
    "gh_log_timeout_seconds": (120, 1, 86400, "seconds", "time limit for reading one CI job log or asking for a rerun"),
    "gh_slow_timeout_seconds": (180, 1, 86400, "seconds", "time limit for reading a whole CI run log or all pull requests"),
    "npm_install_timeout_seconds": (900, 1, 86400, "seconds", "time limit for npm ci"),
    "node_check_timeout_seconds": (30, 1, 86400, "seconds", "time limit for checking installed frontend modules"),
    "fold_timeout_floor_seconds": (900, 1, 86400, "seconds", "shortest total time limit for the merge checks"),
    "fold_timeout_overhead_seconds": (120, 0, 86400, "seconds", "extra time allowed after merge checks for fold command overhead"),
    "merge_check_timeout_seconds": (900, 1, 86400, "seconds", "time limit for a merge check that names none"),
    "quick_build_failure_seconds": (60, 0, 3600, "seconds", "a builder that ends sooner than this with no report counts as broken"),
    "process_term_grace_seconds": (30, 1, 3600, "seconds", "wait after asking a chain to stop, before it is killed"),
    "branch_update_wait_seconds": (60, 5, 3600, "seconds", "wait for GitHub to update a fork's branch"),
    "branch_update_poll_seconds": (5, 1, 60, "seconds", "gap between checks while GitHub updates a fork branch"),
    "github_budget_poll_seconds": (60, 1, 3600, "seconds", "gap between the loop's reads of the GitHub budget"),
    "container_start_wait_seconds": (8, 1, 3600, "seconds", "wait for the egress proxy container to be ready"),
    "container_probe_timeout_seconds": (1, 1, 60, "seconds", "time limit for one socket check while waiting for the egress proxy"),
    "land_timeout_seconds": (1500, 1, 86400, "seconds", "time limit for landing one pull request"),
    "term_shots_timeout_seconds": (1800, 1, 86400, "seconds", "time limit for terminal screenshots"),
    "ui_stack_timeout_seconds": (1200, 1, 86400, "seconds", "time limit for starting the UI stack"),
    "janitor_timeout_seconds": (120, 1, 86400, "seconds", "time limit for the worktree janitor's git commands"),
    "process_scan_timeout_seconds": (60, 1, 86400, "seconds", "time limit for listing processes and folder sizes"),
    "report_timeout_seconds": (120, 1, 86400, "seconds", "time limit for one report command"),
    "board_pick_timeout_seconds": (120, 1, 86400, "seconds", "time limit for the board's pick command"),
    "http_timeout_seconds": (60, 1, 86400, "seconds", "time limit for the board's price download"),
    "agent_probe_timeout_seconds": (8, 1, 3600, "seconds", "time limit for testing an agent command on the board"),
    "signing_timeout_seconds": (10, 1, 3600, "seconds", "time limit for signing a GitHub App token"),
    "remote_cleanup_timeout_seconds": (30, 1, 3600, "seconds", "time limit for removing files on a remote runner"),
    "agent_start_timeout_seconds": (10, 1, 3600, "seconds", "time limit for starting or stopping an agent service"),
    "service_query_timeout_seconds": (5, 1, 3600, "seconds", "time limit for querying or waiting on an agent service"),
    "worker_scan_timeout_seconds": (5, 1, 3600, "seconds", "time limit for checking whether an old worker is alive"),
    "container_command_timeout_seconds": (15, 1, 3600, "seconds", "time limit for a container command"),
    "container_cleanup_timeout_seconds": (8, 1, 3600, "seconds", "time limit for removing containers and networks"),
    "container_logs_timeout_seconds": (10, 1, 3600, "seconds", "time limit for reading container logs"),
    "container_worker_timeout_seconds": (3600, 1, 604800, "seconds", "time limit for a container worker given none"),
    "worker_stop_timeout_seconds": (25, 1, 3600, "seconds", "time limit for stopping a worker"),
    "checkpoint_stop_timeout_seconds": (5.0, 1, 3600, "seconds", "wait for the checkpoint thread to stop"),
    "ui_screenshot_desktop_width_pixels": (1440, 320, 7680, "pixels", "width of the desktop screenshot viewport"),
    "ui_screenshot_desktop_height_pixels": (900, 240, 4320, "pixels", "height of the desktop screenshot viewport"),
    "ui_screenshot_tablet_width_pixels": (820, 320, 7680, "pixels", "width of the tablet screenshot viewport"),
    "ui_screenshot_tablet_height_pixels": (1180, 240, 4320, "pixels", "height of the tablet screenshot viewport"),
    "ui_screenshot_phone_width_pixels": (390, 320, 7680, "pixels", "width of the phone screenshot viewport"),
    "ui_screenshot_phone_height_pixels": (844, 240, 4320, "pixels", "height of the phone screenshot viewport"),
    "ui_screenshot_load_wait_milliseconds": (1500, 0, 60000, "milliseconds", "wait after a UI route loads before taking a screenshot"),
    "ui_screenshot_theme_wait_milliseconds": (300, 0, 60000, "milliseconds", "wait after changing the screenshot theme"),
}


def tune(name: str):
    """The value of one [tuning] setting. Read it where it is used: the configuration may load after the module."""
    return CFG.tuning.get(name, TUNING[name][0])


def check_tuning(table) -> dict:
    """[tuning] as given, or one line naming the setting that is unknown, of the wrong type or out of range."""
    if not isinstance(table, dict):
        raise SystemExit("settings [tuning] must be a table")
    for name, value in table.items():
        if name not in TUNING:
            raise SystemExit(f"settings [tuning] {name!r}: unknown setting (docs/OPERATOR.md lists them)")
        default, low, high = TUNING[name][:3]
        kinds = (int,) if type(default) is int and all(type(bound) is int for bound in (low, high)) else (int, float)
        if type(value) not in kinds or not low <= value <= high:  # a NaN fails the comparison
            kind = "a whole number" if kinds == (int,) else "a number"
            raise SystemExit(f"settings [tuning] {name} = {value!r}: expected {kind} from {low} to {high}")
    return dict(table)


def parse_required_checks(
    raw: str, *, strict_json: bool = False, strip_legacy: bool = True
) -> tuple[str, ...]:
    """Only a json: array of strings opts in. A name like json:ci/tests is still literal."""
    if raw.startswith("json:"):
        try:
            parsed = json.loads(raw[5:])
        except ValueError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(check, str) for check in parsed):
            if any(not check.strip() for check in parsed):
                raise ValueError("Required CI check names must not be empty or whitespace-only.")
            return tuple(parsed)
        if strict_json:
            raise ValueError("Required CI checks must be a JSON array of check names (strings).")
    checks = raw.split(",")
    if strip_legacy:
        checks = [check.strip() for check in checks]
    return tuple(filter(None, checks))


def _sandbox_profiles(raw, *, runner_type=None):
    """Validate the deliberately small, fail-closed profile format."""
    if not isinstance(raw, dict):
        raise SystemExit("settings [agent].sandbox_profiles must be a table")
    profiles = {}
    fields = {"writable", "network", "env_allowlist", "home", "permission_mode", "backend",
              "egress_allowlist"}
    for name, values in raw.items():
        if not isinstance(name, str) or not name or not isinstance(values, dict):
            raise SystemExit(f"settings sandbox profile {name!r} must be a named table")
        unknown = set(values) - fields
        if unknown:
            raise SystemExit(f"settings sandbox profile {name!r} has unknown fields: {', '.join(sorted(unknown))}")
        writable = values.get("writable", [])
        allowlist = values.get("env_allowlist")
        egress_allowlist = values.get("egress_allowlist")
        if not isinstance(writable, list) or not all(isinstance(path, str) and path for path in writable):
            raise SystemExit(f"sandbox profile {name!r} writable must be a list of paths")
        if any(not Path(path).expanduser().is_absolute() for path in writable):
            raise SystemExit(f"sandbox profile {name!r} writable paths must be absolute")
        if allowlist is not None and (not isinstance(allowlist, list) or not all(isinstance(key, str) for key in allowlist)):
            raise SystemExit(f"sandbox profile {name!r} env_allowlist must be a list of names")
        if egress_allowlist is not None:
            if not isinstance(egress_allowlist, list) or not all(
                isinstance(host, str) and host for host in egress_allowlist
            ):
                raise SystemExit(f"sandbox profile {name!r} egress_allowlist must be a list of public hosts")
            normalized_hosts = []
            for raw_host in egress_allowlist:
                try:
                    host = raw_host.rstrip(".").encode("idna").decode("ascii").lower()
                except UnicodeError as exc:
                    raise SystemExit(
                        f"sandbox profile {name!r} egress_allowlist entries must be public IPs or DNS hosts"
                    ) from exc
                try:
                    address = ipaddress.ip_address(host)
                except ValueError:
                    if (not host or len(host) > 253 or "." not in host
                            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                   for label in host.split("."))
                            or host.endswith((".local", ".localhost", ".internal"))):
                        raise SystemExit(
                            f"sandbox profile {name!r} egress_allowlist entries must be public IPs or DNS hosts"
                        )
                else:
                    if not address.is_global or address.is_reserved:
                        raise SystemExit(
                            f"sandbox profile {name!r} egress_allowlist cannot include private or reserved addresses"
                        )
                if host not in normalized_hosts:
                    normalized_hosts.append(host)
            if runner_type is not None and runner_type != "container":
                raise SystemExit(
                    f"sandbox profile {name!r} egress_allowlist needs [runner].type = \"container\"; "
                    "set [runner].type to \"container\" or remove egress_allowlist from this profile"
                )
        network = values.get("network", True)
        home = values.get("home", "inherit")
        permission = values.get("permission_mode", "read-only")
        backend = values.get("backend", "auto")
        if type(network) is not bool:
            raise SystemExit(f"sandbox profile {name!r} network must be true or false")
        if network is False and egress_allowlist:
            raise SystemExit(
                f"sandbox profile {name!r} sets network = false with a non-empty egress_allowlist; "
                "remove network = false (the allowlist already limits egress) or set egress_allowlist = [] to deny everything"
            )
        if home not in ("inherit", "per-stage"):
            raise SystemExit(f"sandbox profile {name!r} home must be inherit or per-stage")
        if permission not in ("read-only", "read-write"):
            raise SystemExit(f"sandbox profile {name!r} permission_mode must be read-only or read-write")
        if backend not in ("auto", "bwrap"):
            raise SystemExit(f"sandbox profile {name!r} backend {backend!r} cannot be applied")
        profiles[name] = {"writable": tuple(str(Path(path).expanduser()) for path in writable),
                          "network": network, "env_allowlist": tuple(allowlist) if allowlist is not None else None,
                          "home": home, "permission_mode": permission, "backend": backend,
                          "egress_allowlist": tuple(normalized_hosts) if egress_allowlist is not None else None}
    return profiles


class Cfg:
    """Flat view over the settings. Every attribute is resolved (paths absolute, env applied). load() fills this same
    object in place, so a module that did `from config import CFG` holds the configured one after configure()."""

    def __init__(self):
        self.load({}, env={}, near=UNSET, fallback=UNSET, folder=UNSET)

    def load(self, data: dict, *, env: dict, near: Path, fallback: Path, folder=None) -> None:
        """folder None = standalone (XDG state folders, env overrides). Otherwise every folder sits under folder and env
        is whatever the caller passes (a host passes {}), so no variable can move anything."""
        standalone = folder is None
        repo = data.get("repo", {})
        acc = data.get("accounts", {})
        if not isinstance(acc, dict):
            raise SystemExit("settings [accounts] must be a table")
        paths = data.get("paths", {})
        labels = data.get("labels", {})
        chlog = data.get("changelog", {})
        ui = data.get("ui", {})
        board = data.get("board", {})
        agent = data.get("agent", {})
        trip = data.get("tripwire", {})
        proj = data.get("project", {})
        notify = data.get("notify", {})
        if not isinstance(notify, dict):
            raise SystemExit("settings [notify] must be a table")
        updates = data.get("updates", {})
        budgets = data.get("budgets", {})
        tools = data.get("tools", {})
        self.runner = dict(data.get("runner", {}))  # opt-in stage execution away from the controller
        land = data.get("land", {})
        self.board_actions = board.get("actions", []) if isinstance(board, dict) else []
        compute = data.get("compute", {})
        self.limits = dict(data.get("limits", {}))  # overrides flow.json limits.<name>.value, e.g. prs_at_once = 12
        self.tuning = check_tuning(data.get("tuning", {}))
        self.compute_enabled = compute.get("enabled", False) is True
        self.compute_instance_type = str(compute.get("instance_type") or "")
        self.compute_storage_gb = compute.get("storage_gb")
        self.budgets = {
            "enabled": budgets.get("enabled", False) is True,
            "sizes": budgets.get("sizes", {}),
            "tags": budgets.get("tags", {}),
            "overrides": budgets.get("overrides", {}),
        }

        self.slug = env.get("KIT_REPO") or repo.get("slug", "")
        if not isinstance(self.slug, str):
            raise SystemExit("settings [repo] slug must be a string")
        self.owner, _, self.name = self.slug.partition("/")
        # unset, malformed or the template placeholder: not configured. Nothing crashes; callers check this flag.
        self.configured = bool(SLUG_RE.match(self.slug)) and self.slug != TEMPLATE_SLUG
        self.branch = repo.get("default_branch", "main")
        self.import_guard = repo.get("import_guard", "")            # module whose import must resolve inside a worktree
        self.src_globs = tuple(repo.get("src_globs", ("packages/*/src", "src")))
        self.rules_doc = repo.get("rules_doc", "CONTRIBUTING.md")   # the repo rules every agent skims
        self.run_prefix = list(repo.get("run_prefix", []))           # merge-check command prefix, {wt} = worktree; empty = python
        self.checkout = Path(env.get("KIT_CHECKOUT") or _p(repo.get("checkout") or ("~/dev/repo" if standalone else str(UNSET)), near, fallback))
        self.python = Path(env.get("KIT_PYTHON") or _p(repo.get("python") or str(self.checkout / ".venv/bin/python"), near, fallback))

        self.authors = tuple(acc.get("authors", []))
        self.trusted = tuple(acc.get("trusted", []))
        self.merger = env.get("KIT_MERGER") or acc.get("merger", "")
        self.approver_of = dict(acc.get("approver_of", {}))
        raw_checks = env.get("KIT_CHECKS")
        if raw_checks:
            self.checks = parse_required_checks(raw_checks)
        else:
            configured_checks = acc.get("checks", [])
            if not isinstance(configured_checks, list) or any(
                not isinstance(check, str) or not check.strip() for check in configured_checks
            ):
                raise SystemExit("settings accounts.checks must be an array of non-blank check names (strings)")
            self.checks = tuple(configured_checks)

        if standalone:
            self.work_configured = _p(paths.get("work") or str(state_home() / "work"), near, fallback)  # what the file says, before any KIT_WORK override
            self.work = Path(env.get("KIT_WORK") or self.work_configured)
            self.worktree_root = Path(env.get("PR_CHAIN_WT_ROOT") or _p(paths.get("worktree_root") or str(state_home() / "wt"), near, fallback))
        else:
            self.work_configured = self.work = folder / "work"
            self.worktree_root = folder / "wt"
        self.agent = env.get("KIT_AGENT") or AGENT
        self.train = Path(env["KIT_TRAIN"]) if env.get("KIT_TRAIN") else self.worktree_root.parent / f"{self.agent}-train"  # beside the stage worktrees
        self.lane_root = _p(paths["lane_root"], near, fallback) if paths.get("lane_root") else self.worktree_root.parent
        self.board_config = _p(paths["board_config"], near, fallback) if paths.get("board_config") else ""
        allowed_hosts = board.get("allowed_hosts", [])
        if not isinstance(allowed_hosts, list) or any(not isinstance(host, str) or not host for host in allowed_hosts):
            raise SystemExit("settings [board] allowed_hosts must be a list of nonempty host strings")
        self.board_allowed_hosts = tuple(host.lower() for host in allowed_hosts)
        self.lane_status_dir = _p(paths["lane_status_dir"], near, fallback) if paths.get("lane_status_dir") else None  # <dir>/*<pr>*/STATUS.md of other writers
        # models.json; commands.json and profiles.json are read from the same folder
        self.models_file = Path(env.get("PR_CHAIN_MODELS_FILE") or (_p(paths["models_file"], near, fallback) if paths.get("models_file") else CHAIN_DIR / "models.json"))

        self.human_label = labels.get("human_approved", "human-approved")
        self.block_labels = frozenset(labels.get("blocked", []))

        self.changelog_forbidden = tuple(chlog.get("forbidden", []))
        self.fragment_dir = chlog.get("fragment_dir", "")

        self.ui_enabled = ui.get("enabled", True)
        if not isinstance(self.ui_enabled, bool):
            raise SystemExit("settings [ui] enabled must be a boolean")
        self.ui_paths_re = ui.get("paths_regex", r"(\.tsx$|\.css$|\.html$)")
        self.ui_proof_re = ui.get("proof_regex", r"frontend/tests/.+\.mjs$")
        self.ui_frontend_dir = ui.get("frontend_dir", "")
        build_dirs = ui.get("build_dirs", [f"{self.ui_frontend_dir}/dist" if self.ui_frontend_dir else "dist"])
        if not isinstance(build_dirs, list) or not all(
                isinstance(name, str) and Path(name).parts and not Path(name).is_absolute()
                and not {"..", ".git"} & set(Path(name).parts) for name in build_dirs):
            raise SystemExit("settings [ui] build_dirs must be a list of folders inside the repository")
        self.ui_build_dirs = tuple(build_dirs)
        self.ui_stamp_file = ui.get("stamp_file", "")
        self.ui_stack_script = _p(ui["stack_script"], near, fallback) if ui.get("stack_script") else None
        self.ui_shoot_script = _p(ui["shoot_script"], near, fallback) if ui.get("shoot_script") else CHAIN_DIR / "ui_shoot.py"
        self.term_shots_script = _p(ui["term_shots_script"], near, fallback) if ui.get("term_shots_script") else None
        self.playwright_browsers = _p(ui["playwright_browsers_path"], near, fallback) if ui.get("playwright_browsers_path") else None

        # [land]: "pr" lands each approved PR on its own; "batch" lands approved PRs together through one batch PR
        self.land_mode = land.get("mode", "pr")
        if self.land_mode not in ("pr", "batch"):
            logging.getLogger(__name__).warning('settings [land] mode = %r is not "pr" or "batch"; using "pr"', self.land_mode)
            self.land_mode = "pr"
        age = land.get("max_base_age_hours", 48)
        if not shared_config.is_finite_number(age) or age < 0:
            raise SystemExit(f"settings [land] max_base_age_hours = {age!r}: it must be a finite number, 0 or more")
        self.max_base_age_hours = float(age)
        turn = land.get("merge_bot_wait_seconds", 0)
        if not shared_config.is_finite_number(turn) or not 0 <= turn <= 900:  # the landing script itself is stopped after 1500 s
            raise SystemExit(f"settings [land] merge_bot_wait_seconds = {turn!r}: it must be a number from 0 to 900")
        self.merge_bot_wait_seconds = float(turn)
        self.batch_branch_prefix = str(land.get("batch_branch_prefix") or "merge-flow/batch")
        # only a value from the file is checked: loading the defaults needs no git
        if land.get("batch_branch_prefix") and subprocess.run(
                ["git", "check-ref-format", "--branch", f"{self.batch_branch_prefix}-x"], capture_output=True).returncode:
            raise SystemExit(f"settings [land] batch_branch_prefix = {self.batch_branch_prefix!r}: not a valid git branch prefix")

        self.gh = str(tools.get("gh") or "")  # [tools] gh: the gh binary; empty = the first gh on PATH
        deny_prefixes = agent.get("env_deny_prefixes", [])
        if not isinstance(deny_prefixes, list) or any(not isinstance(p, str) or not p for p in deny_prefixes):
            raise SystemExit("settings [agent].env_deny_prefixes must be a list of nonempty strings")
        self.env_deny_prefixes = tuple(deny_prefixes)
        agent_env = agent.get("env", {})
        if not isinstance(agent_env, dict):
            raise SystemExit("settings [agent].env must be a table")
        self.agent_env = dict(agent_env)
        # [agent] env_allowlist: when set (even empty) a stage agent sees only these names plus [agent] env. None = off.
        allowlist = agent.get("env_allowlist")
        if allowlist is not None and (not isinstance(allowlist, list) or not all(isinstance(key, str) for key in allowlist)):
            raise SystemExit("settings [agent].env_allowlist must be a list of names")
        self.env_allowlist = tuple(allowlist) if allowlist is not None else None
        self.agent_home = str(agent.get("home") or "")  # "per-stage": a fresh HOME for every stage agent; "" = the parent's
        controls = agent.get("supervised_controls", False)
        if not isinstance(controls, bool):
            raise SystemExit("settings [agent].supervised_controls must be a boolean")
        self.supervised_controls = controls
        require_sandbox = agent.get("require_sandbox", True)
        if not isinstance(require_sandbox, bool):
            raise SystemExit("settings [agent].require_sandbox must be a boolean")
        self.require_sandbox = require_sandbox  # reviewers refuse to start without sandbox-exec
        self.recover_runs = agent.get("recover_runs", False) is True  # persist stage process identity for crash recovery
        self.sandbox_profiles = _sandbox_profiles(agent.get("sandbox_profiles", {}),
                                                  runner_type=self.runner.get("type", "local"))
        self.stage_profiles = dict(agent.get("stage_profiles", {}))
        for role, name in self.stage_profiles.items():
            if not isinstance(role, str) or not isinstance(name, str) or name not in self.sandbox_profiles:
                raise SystemExit(f"settings [agent].stage_profiles.{role}: unknown sandbox profile {name!r}")

        self.tripwire_file = _p(trip["settings_file"], near, fallback) if trip.get("settings_file") else None

        self.field_guide = _p(proj["field_guide"], near, fallback) if proj.get("field_guide") else None

        # [[merge_checks]] the fold runs on the PR merged with main: name, match (globs on changed paths), cmd (list;
        # "{files}" = the matched files; the check runs once when any changed file matches), timeout (seconds).
        # None configured = the Python default (ruff E9/F63/F7/F82 on changed .py, pytest on changed test_*.py).
        self.merge_checks = [dict(name=c["name"], match=tuple(c.get("match", ["*"])), cmd=list(c["cmd"]),
                                  timeout=int(c.get("timeout", self.tuning.get("merge_check_timeout_seconds", TUNING["merge_check_timeout_seconds"][0])))) for c in data.get("merge_checks", [])]
        self.notify_cmd = notify.get("command", "")  # pages the operator when the loop is down; empty = no page
        self.updates_enabled = isinstance(updates, dict) and updates.get("enabled", False) is True
        raw_interval = updates.get("check_interval_hours", 6) if isinstance(updates, dict) else 6
        if type(raw_interval) in (int, float) and 0 < raw_interval <= sys.float_info.max / 3600:
            self.updates_check_interval_hours = raw_interval
        else:
            self.updates_check_interval_hours = 6
        raw_minutes = updates.get("drain_resume_minutes", 20) if isinstance(updates, dict) else 20
        self.updates_drain_resume_minutes = raw_minutes if type(raw_minutes) in (int, float) and 0 <= raw_minutes <= 1440 else 20

        deps = data.get("dependencies", {})
        if not isinstance(deps, dict):
            raise SystemExit("settings [dependencies] must be a table")
        raw_dep_authors = deps.get("authors", list(DEFAULT_DEP_AUTHORS))
        if not isinstance(raw_dep_authors, list) or not all(isinstance(a, str) and a.strip() for a in raw_dep_authors):
            raise SystemExit("settings [dependencies].authors must be a list of non-empty strings")
        self.dep_authors = tuple(raw_dep_authors)
        dep_policy = deps.get("land_policy", "major_human")
        if dep_policy not in VALID_LAND_POLICIES:
            raise SystemExit(
                f"settings [dependencies].land_policy = {dep_policy!r}: must be one of {', '.join(VALID_LAND_POLICIES)}"
            )
        self.dep_land_policy = dep_policy
        dep_paths_re = str(deps.get("human_paths_regex", "") or "")
        if dep_paths_re:
            try:
                re.compile(dep_paths_re)
            except re.error as exc:
                raise SystemExit(f"settings [dependencies].human_paths_regex is not a valid regex: {exc}") from None
        self.dep_human_paths_re = dep_paths_re


CFG = Cfg()                       # unconfigured: nothing is read until configure_standalone() runs
CONFIGURED = False                # set by either configure call
CFG_PATH = None                   # the file configure_standalone() read; None for a host
FLOW_FILE = CHAIN_DIR / "flow.json"
PROMPTS_BASE = CHAIN_DIR / "prompts"
PROMPTS_USER = UNSET / "prompts"  # where a user's prompt edits live; set by either configure call


SHARED_CONFIG = None
SHARED_PATHS = {}
SHARED_PROMPTS = {}


def _configure_manifest(path):
    global SHARED_CONFIG, SHARED_PATHS, SHARED_PROMPTS, CFG_PATH, FLOW_FILE, PROMPTS_USER, CONFIGURED
    try:
        sections, paths, prompts, guide = shared_config.load_manifest(path)
        shared_config.validate_workflow(sections["workflow"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SystemExit(f"invalid shared configuration: {exc}") from exc
    settings = sections["settings"]
    CFG.load(settings, env=dict(os.environ), near=path.parent, fallback=ROOT)
    CFG.field_guide = guide
    CFG.models_file = paths["models"]
    CFG_PATH = path
    FLOW_FILE = paths["workflow"]
    PROMPTS_USER = path.parent / "prompts"
    SHARED_CONFIG, SHARED_PATHS, SHARED_PROMPTS = sections, paths, prompts
    CONFIGURED = True
    return CFG


def migrate_legacy_config(old: Path, destination: Path) -> Path:
    """Convert legacy settings once, validating before publishing the new folder."""
    old = old.expanduser().resolve()
    destination = destination.expanduser().resolve()
    try:
        settings = tomllib.loads(old.read_text(encoding="utf-8"))
        paths = settings.setdefault("paths", {})
        legacy_models_file = paths.pop("models_file", None)
        source = (Path(os.environ["PR_CHAIN_MODELS_FILE"]) if os.environ.get("PR_CHAIN_MODELS_FILE")
                  else _p(legacy_models_file or str(CHAIN_DIR / "models.json"), old.parent, ROOT))
        # Relative paths used to resolve beside the TOML or in the kit.
        for section, keys in (("repo", ("checkout", "python")),
                              ("paths", ("lane_root", "lane_status_dir", "board_config")),
                              ("ui", ("stack_script", "shoot_script", "term_shots_script", "playwright_browsers_path")),
                              ("tripwire", ("settings_file",))):
            for key in keys:
                if settings.get(section, {}).get(key):
                    path = _p(settings[section][key], old.parent, ROOT)
                    # A virtual environment's interpreter is a symlink: resolving it would drop the environment.
                    settings[section][key] = os.path.abspath(path) if key == "python" else str(path.resolve())
        # Legacy batch-ready saves cannot land without shared claim records.
        # Keep the old work untouched and create fresh siblings for the shared workflow.
        old_work = Path(os.environ["KIT_WORK"]) if os.environ.get("KIT_WORK") else _p(
            paths.get("work") or str(state_home() / "work"), old.parent, ROOT
        )
        work = destination.with_name(destination.name + "-work")
        wt = destination.with_name(destination.name + "-wt")
        if work.exists() or wt.exists():
            suffix = uuid.uuid4().hex
            work = work.with_name(f"{work.name}-{suffix}")
            wt = wt.with_name(f"{wt.name}-{suffix}")
        paths.update(work=str(work), worktree_root=str(wt))
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise ValueError(f"shared config destination already exists: {destination}")
        # Legacy TOML setups executed agent CLIs directly on the host with host sign-ins.
        settings.setdefault("runner", {"type": "host"})
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".legacy-config-") as scratch:
            manifest = shared_config.create_manifest(Path(scratch) / "config", ROOT, settings)
            target = manifest.parent / "models.json"
            data = shared_config.read_object(target)
            # Missing/empty roles default to cmd:codex-luna-max.
            defaults = dict.fromkeys(
                ("review", "fix", "build", "scout", "gate", "ui", "redesign", "escalate", "addendum"),
                "cmd:codex-luna-max",
            )
            roles = shared_config.read_object(source) if source.is_file() else {}
            if unknown := roles.keys() - defaults.keys():
                raise ValueError(f"models.role_models: unknown roles {', '.join(sorted(unknown))}")
            data["role_models"] = {role: roles.get(role) or builtin for role, builtin in defaults.items()}
            stock_commands = shared_config.read_object(ROOT / "chain" / "commands.json")
            for key in ("commands", "profiles"):
                file = source.with_name(key + ".json")
                data[key] = shared_config.read_object(file) if file.is_file() else {}
            if "codex-luna-max" in stock_commands:
                data["commands"].setdefault("codex-luna-max", stock_commands["codex-luna-max"])
            for name, profile in data["profiles"].items():
                if not isinstance(profile, dict) or profile.keys() - defaults.keys():
                    raise ValueError(f"models.{name}: expected a mapping of known roles")
                # The old board's write_models merged the profile into the current map.
                data["profiles"][name] = {**data["role_models"],
                                          **{role: value or defaults[role] for role, value in profile.items()}}
            shared_config.write_json_atomic(target, data, indent=2, newline=True)
            # Operator files the board reads beside the models: providers and the pricing override.
            for extra in ("providers.json", "rates.json"):
                if source.with_name(extra).is_file():
                    shutil.copyfile(source.with_name(extra), manifest.parent / extra)
            # Preserve prompt edits and the project guide, if present.
            for prompt in (old.parent / "prompts").glob("*.md"):
                target_prompt = manifest.parent / "prompts" / prompt.name
                if target_prompt.is_file():
                    shutil.copyfile(prompt, target_prompt)
            guide = settings.get("project", {}).get("field_guide")
            if guide:
                source_guide = _p(guide, old.parent, ROOT)
                if source_guide.is_file():
                    shutil.copyfile(source_guide, manifest.parent / "prompts" / "project-field-guide.md")
            sections, files, _, _ = shared_config.load_manifest(manifest)
            shared_config.validate_workflow(sections["workflow"])
            candidate = Cfg()
            candidate.load(sections["settings"], env={}, near=manifest.parent, fallback=ROOT)
            _load_flow(files["workflow"], candidate)
            created = []
            try:
                for folder in (work, wt):
                    folder.mkdir()
                    created.append(folder)
                # The operator's holds and stop switches live in the work folder: they must outlive the move.
                for name in ("exclude.txt", "exclude-issues.txt", "NO-BUILD", "STOP", "board-config.json"):
                    if old_work and (old_work / name).is_file():
                        shutil.copy2(old_work / name, work / name)
                # A pull request a person parked stays parked: that hold is read from this saved state, not from its label.
                for saved in (old_work.glob("prs/*/STATE.json") if old_work else ()):
                    try:
                        state = json.loads(saved.read_text(encoding="utf-8"))
                        held = {state.get(field) for field in ("operator_stopped", "status")}
                    except (OSError, ValueError, TypeError, AttributeError):  # an unreadable save is not a hold
                        continue
                    if held & {True, "NEEDS-PERSON", "STUCK", "POLICY-HOLD"} or (
                        state.get("status") == "STOPPED"
                        and str(state.get("why") or "").startswith("STOP file")
                    ):
                        (work / "prs" / saved.parent.name).mkdir(parents=True)
                        shutil.copy2(saved, work / "prs" / saved.parent.name / "STATE.json")
                os.rename(manifest.parent, destination)
            except BaseException:
                for folder in reversed(created):
                    shutil.rmtree(folder, ignore_errors=True)
                raise
        return destination / "config.json"
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise SystemExit(f"invalid legacy configuration: {exc}") from None


def _legacy_probe(path: Path) -> bool:
    # The old updater's compatibility check uses python -c SCRIPT <chain dir>.
    # Its board activation check uses -c SCRIPT <release dir> with the stock TOML.
    # Normal bin entry points have a script filename in argv[0].
    if sys.argv[0] != "-c" or len(sys.argv) != 2:
        return False
    argument = Path(sys.argv[1]).resolve()
    if argument == CHAIN_DIR:
        if path != ROOT / "pr-chain.toml" and not (path.parent / "config" / "config.json").is_file():
            destination = path.parent / "config"
            if destination.exists():
                raise SystemExit("invalid legacy configuration: config destination already exists")
            if not os.access(path.parent, os.W_OK | os.X_OK):
                raise SystemExit("invalid legacy configuration: directory containing pr-chain.toml is not writable")
        return True
    return argument == ROOT and path == ROOT / "pr-chain.toml"


def configure_standalone() -> Cfg:
    """Load the configuration folder, converting an old install on first use."""
    path = _cfg_path().expanduser().resolve()
    if path.suffix.lower() == ".json":
        return _configure_manifest(path)
    if path.suffix.lower() != ".toml":
        raise SystemExit("pr-chain: no configuration yet. Run `pr-chain init`, or set PR_CHAIN_CONFIG to a config.json.")
    destination = path.parent / "config"
    manifest = destination / "config.json"
    if _legacy_probe(path):
        if manifest.is_file() and path != ROOT / "pr-chain.toml":
            return _configure_manifest(manifest)
        scratch = tempfile.TemporaryDirectory(prefix="pr-chain-legacy-probe-")
        atexit.register(scratch.cleanup)
        return _configure_manifest(migrate_legacy_config(path, Path(scratch.name) / "config"))
    converted = False
    if not manifest.is_file():
        if not path.is_file() or path == ROOT / "pr-chain.toml":
            raise SystemExit("pr-chain: no configuration yet. Run `pr-chain init`, or set PR_CHAIN_CONFIG to a config.json.")
        with (path.parent / ".config-migration.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not manifest.is_file():
                migrate_legacy_config(path, destination)
                converted = True
    service_start = Path(sys.argv[0]).name in {"pr-chain-loop", "pr-chain-board"}
    if converted or service_start or sys.stderr.isatty():
        print(f"pr-chain: configuration now lives at {manifest}; the pr-chain.toml is no longer read.",
              file=sys.stderr, flush=True)
    return _configure_manifest(manifest)


def ensure_standalone() -> Cfg:
    """For a script run on its own (a land script, the janitor): configure from the file and environment unless a host
    or an earlier call already did."""
    return CFG if CONFIGURED else configure_standalone()


def _updates_table():
    return shared_config.read_object(SHARED_PATHS["settings"]).get("updates", {})


def updates_enabled() -> bool:
    """Read the opt-in toggle fresh so `pr-chain updates disable` takes effect in a live loop."""
    if CFG_PATH is None or not CFG_PATH.is_file():
        return False
    try:
        updates = _updates_table()
        return isinstance(updates, dict) and updates.get("enabled", False) is True
    except (OSError, ValueError):
        return False


def updates_check_interval_seconds() -> int:
    """Read [updates] check_interval_hours fresh; defaults to 6 hours on missing or invalid values."""
    default = 6 * 3600
    if CFG_PATH is None or not CFG_PATH.is_file():
        return default
    try:
        updates = _updates_table()
        if not isinstance(updates, dict):
            return default
        hours = updates.get("check_interval_hours", 6)
        if type(hours) in (int, float) and 0 < hours <= sys.float_info.max / 3600:
            return max(60, round(hours * 3600))
    except (OSError, ValueError):
        pass
    return default


def prompt_file(name: str) -> Path:
    """The prompt the chain uses: the user's edited copy when there is one, else the installed kit's (#1041)."""
    return SHARED_PROMPTS[name]


def prompt_copy(name: str) -> Path:
    """Where an edit of this prompt is saved: the copy beside the configuration, never the kit's own file."""
    return shared_config.relative_file(CFG_PATH.parent, SHARED_CONFIG["prompts"]["templates"][name.removesuffix(".md")])


def prompt_names() -> list:
    return sorted(SHARED_PROMPTS)


def load_flow() -> dict:
    """flow.json with settings [limits] applied on top (the flow itself always comes from the kit)."""
    return _load_flow(FLOW_FILE, CFG)


def _load_flow(path, cfg):
    flow = json.loads(path.read_text())
    for k, v in cfg.limits.items():
        if k not in flow["limits"]:
            raise SystemExit(f"settings [limits] {k}: not a flow.json limit (known: {', '.join(sorted(flow['limits']))})")
        flow["limits"][k]["value"] = v
    agent_limit(flow["limits"]["agent_timeout_minutes"]["value"], "agent_timeout_minutes")
    agent_limit(flow["limits"]["daily_token_cap"]["value"], "daily_token_cap")
    for role, value in flow.get("agent_calls", {}).items():
        agent_limit(value, f"agent_calls.{role}")
    return flow


def agent_limit(value, name):
    """Reject values that could silently disable a timeout or advisory call budget."""
    if not shared_config.is_finite_number(value) or (value < 0 and value != -1):
        raise SystemExit(f"{name}: expected -1 (unlimited) or a finite nonnegative number; got {value!r}")
    return value


def agent_timeout(flow_timeout, override):
    """Return seconds, or None for -1; the environment override is already in seconds."""
    if override:
        try:
            seconds = float(override)
        except ValueError:
            raise SystemExit(f"CHAIN_AGENT_TIMEOUT: expected -1 or nonnegative seconds; got {override!r}") from None
        agent_limit(seconds, "CHAIN_AGENT_TIMEOUT")
        return None if seconds == -1 else seconds
    agent_limit(flow_timeout, "agent_timeout_minutes")
    return None if flow_timeout == -1 else flow_timeout * 60


def kit_env_defaults():
    """os.environ.setdefault calls so the vendored agent-kit kit.py picks the toml up unchanged."""
    for k, v in (("KIT_REPO", CFG.slug), ("KIT_CHECKOUT", str(CFG.checkout)),
                 ("KIT_PYTHON", str(CFG.python)), ("KIT_MERGER", CFG.merger),
                 ("KIT_CHECKS", "json:" + json.dumps(CFG.checks)),
                 ("KIT_MERGE_BOT_WAIT", str(CFG.merge_bot_wait_seconds)),
                 # the fold worktree sits beside the stage worktrees, inside the same root (not agent-kit's ~/wt default)
                 ("KIT_TRAIN", str(CFG.train))):
        if v:
            os.environ.setdefault(k, v)


GH_FALLBACKS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")


def gh_bin() -> str:
    """The gh to run: [tools] gh when set, else the first gh on PATH, else a known install path, else plain "gh"."""
    return CFG.gh or shutil.which("gh") or next((g for g in GH_FALLBACKS if os.path.exists(g)), "gh")


def child_env(environ=None) -> dict:
    """The environment for a child process (a stage agent, a ruff run): the parent's variables minus every KIT_,
    PR_CHAIN_, GH_, GITHUB_ or configured prefix. HOME and PATH stay unless explicitly denied."""
    src = os.environ if environ is None else environ
    return {k: v for k, v in src.items() if not k.startswith(ENV_PREFIXES + CFG.env_deny_prefixes)}


TOKEN_PREFIXES = ("ghp_", "github_pat_", "gho_", "ghs_", "ghu_")  # GitHub token formats: a value like this is never passed on


def stage_env(extra=None, home=None, environ=None, profile=None) -> dict:
    """The environment for one stage agent. Default: child_env() plus extra plus [agent] env. With [agent] env_allowlist
    set: only the listed names from the parent (still without built-in and configured denied prefixes), then extra and
    [agent] env, and every value that starts like a GitHub token is dropped whatever its name. Mise stays on the
    original HOME so a command can safely set its own HOME. home replaces HOME."""
    src = os.environ if environ is None else environ
    allowlist = profile["env_allowlist"] if profile else CFG.env_allowlist
    if allowlist is None:
        env = child_env(src)
    else:
        env = child_env({k: v for k, v in src.items() if k in allowlist})
    env.update(extra or {})
    env.update(CFG.agent_env)
    if allowlist is not None:
        env = {k: v for k, v in env.items() if not str(v).startswith(TOKEN_PREFIXES)}
    keep_mise_home(env, src)
    if home is not None:
        env["HOME"] = str(home)
    return env


def profile_for_stage(role: str):
    """Return the validated named profile selected for a stage, or None for legacy behavior."""
    name = CFG.stage_profiles.get(role)
    if name is None:
        return None
    return {"name": name, **CFG.sandbox_profiles[name]}


def make_stage_home(profile=None):
    """A fresh empty HOME under the work folder when [agent] home = "per-stage", else None. Pair with remove_stage_home."""
    if (profile["home"] if profile else CFG.agent_home) != "per-stage":
        return None
    base = Path(CFG.work) / "stage-home"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="stage-", dir=base))


def remove_stage_home(path) -> None:
    if path is None or not os.path.lexists(path):
        return
    if os.path.islink(path):
        # Remove the link itself; never walk or chmod what it points to.
        try:
            os.unlink(path)
        except OSError as exc:
            logging.getLogger(__name__).error("Could not remove stage HOME link %s: %s", path, exc)
        return
    try:
        shutil.rmtree(path)
        return
    except OSError:
        pass

    # File-descriptor walk with O_NOFOLLOW: a root or child swapped for a symlink is never followed.
    nofollow_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def make_owner_writable(fd):
        try:
            os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | stat.S_IRWXU)
        except OSError:
            pass

    target = Path(path)
    try:
        top = os.open(target, nofollow_dir)
    except OSError:
        top = None
    if top is not None:
        try:
            make_owner_writable(top)
            for _, dirs, _, dir_fd in os.fwalk(".", dir_fd=top, follow_symlinks=False):
                for name in dirs:
                    try:
                        fd = os.open(name, nofollow_dir, dir_fd=dir_fd)
                    except OSError:
                        continue
                    try:
                        make_owner_writable(fd)
                    finally:
                        os.close(fd)
        finally:
            os.close(top)
    try:
        shutil.rmtree(target)
    except OSError as exc:
        logging.getLogger(__name__).error("Could not remove stage HOME %s after retry: %s", target, exc)


def make_stage_tmp(worktree, fresh=False, worktree_root=None):
    """Return this stage worktree's temp folder, kept beside the worktree so Git never sees it."""
    worktree = Path(worktree).resolve()
    root = Path(worktree_root or CFG.worktree_root).resolve()
    if worktree.parent != root:
        raise ValueError(f"stage worktree must be directly under {root}")
    path = worktree.with_name(worktree.name + ".tmp")
    if fresh:
        remove_stage_home(path)
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink():
        raise ValueError(f"stage temp directory must not be a symlink: {path}")
    return path


def remove_stage_tmp(worktree, worktree_root=None):
    """Remove the temp folder paired with a stage worktree."""
    worktree = Path(worktree).resolve()
    root = Path(worktree_root or CFG.worktree_root).resolve()
    if worktree.parent != root:
        return
    remove_stage_home(worktree.with_name(worktree.name + ".tmp"))
