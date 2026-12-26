"""#727: every count, cap, wait time and time limit is a named [tuning] setting, declared once in chain/config.py."""
import ast
import importlib
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")
shared_checkpoint = importlib.import_module("shared_checkpoint")

_config_names = ("CFG", "CONFIGURED", "CFG_PATH", "FLOW_FILE", "PROMPTS_USER", "SHARED_CONFIG", "SHARED_PATHS", "SHARED_PROMPTS")
_saved_config = {name: getattr(config, name) for name in _config_names}
_saved_env = os.environ.copy()
config.CFG = config.Cfg()
config.CONFIGURED = False
config.CFG_PATH = None
config.SHARED_CONFIG = None
config.SHARED_PATHS = {}
config.SHARED_PROMPTS = {}
loader = importlib.machinery.SourceFileLoader("issue727_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
try:
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    loader.exec_module(pc)
finally:
    for name, value in _saved_config.items():
        setattr(config, name, value)
    os.environ.clear()
    os.environ.update(_saved_env)

# name: the v0.1.27 value (resume_prs_per_pass follows #719: -1, every parked pull request)
DEFAULTS = {
    "auto_prs_per_pass": 1, "resume_prs_per_pass": -1, "resume_processes": 2,
    "transient_retry_cap": 10, "rate_limit_retry_cap": 50, "issue_reconsider_cap": 2,
    "batch_land_tries": 2, "batch_red_cap": 2, "batch_strike_cap": 2,
    "fix_agents_estimate": 4, "ci_minutes_estimate": 7.2, "fix_minutes_estimate": 8.4,
    "open_pr_scan_limit": 1000, "batch_pr_scan_limit": 500, "ready_pr_scan_limit": 200, "pick_pr_scan_limit": 100,
    "pick_issue_scan_limit": 500, "open_issue_scan_limit": 400, "link_scan_max_pages": 20,
    "hot_file_commits": 8, "followup_days": 14, "finding_history_limit": 15, "repeated_findings_limit": 5,
    "error_tail_chars": 3000, "build_rest_max_hours": 8,
    "gh_retry_first_wait_seconds": 10, "gh_retry_second_wait_seconds": 30,
    "gh_list_cache_seconds": 60, "gh_read_cache_seconds": 15, "gh_links_cache_seconds": 600,
    "gh_merge_state_cache_seconds": 120, "gh_unknown_merge_retry_seconds": 30,
    "build_error_cooldown_seconds": 900, "legacy_reconsider_window_seconds": 86400,
    "ci_rerun_wait_seconds": 90, "ci_poll_seconds": 60, "ci_wait_minutes": 45,
    "loop_idle_seconds": 20, "loop_busy_wait_seconds": 10, "resume_gap_seconds": 180, "batch_gap_seconds": 180,
    "slot_backoff_first_seconds": 30, "slot_backoff_max_seconds": 600,
    "janitor_interval_seconds": 3600, "quiet_stage_minutes": 45, "lane_status_fresh_hours": 3, "stale_work_hours": 24,
    "github_secondary_first_wait_seconds": 60, "github_secondary_max_wait_seconds": 900,
    "github_min_block_seconds": 60, "github_corrupt_block_seconds": 60, "github_low_water_fraction": 0.10,
    "label_retry_seconds": 3600, "lock_wait_seconds": 60.0, "heartbeat_retry_seconds": 30.0,
    "ownership_wait_seconds": 60.0, "pending_effect_poll_seconds": 1,
    "environment_refresh_seconds": 900, "environment_stale_seconds": 2700,
    "board_cache_seconds": 60, "board_table_cache_seconds": 5, "board_pick_cache_seconds": 180,
    "board_stale_max_seconds": 600, "board_settled_checks_cache_seconds": 600,
    "price_table_max_age_seconds": 86400, "price_table_retry_seconds": 3600, "price_age_warning_days": 30,
    "git_timeout_seconds": 60, "git_push_timeout_seconds": 300, "command_timeout_seconds": 300,
    "gh_call_timeout_seconds": 300, "gh_quick_timeout_seconds": 30, "gh_auth_timeout_seconds": 20,
    "gh_api_timeout_seconds": 60, "gh_diff_timeout_seconds": 90, "gh_log_timeout_seconds": 120,
    "gh_slow_timeout_seconds": 180, "npm_install_timeout_seconds": 900, "node_check_timeout_seconds": 30,
    "quick_build_failure_seconds": 60, "process_term_grace_seconds": 30, "branch_update_wait_seconds": 60,
    "branch_update_poll_seconds": 5,
    "github_budget_poll_seconds": 60, "container_start_wait_seconds": 8,
    "fold_timeout_floor_seconds": 900, "fold_timeout_overhead_seconds": 120,
    "merge_check_timeout_seconds": 900, "land_timeout_seconds": 1500, "term_shots_timeout_seconds": 1800,
    "ui_stack_timeout_seconds": 1200, "janitor_timeout_seconds": 120, "process_scan_timeout_seconds": 60,
    "report_timeout_seconds": 120, "board_pick_timeout_seconds": 120, "http_timeout_seconds": 60,
    "agent_probe_timeout_seconds": 8, "signing_timeout_seconds": 10, "remote_cleanup_timeout_seconds": 30,
    "agent_start_timeout_seconds": 10, "service_query_timeout_seconds": 5, "worker_scan_timeout_seconds": 5,
    "container_command_timeout_seconds": 15, "container_cleanup_timeout_seconds": 8, "container_logs_timeout_seconds": 10,
    "container_worker_timeout_seconds": 3600, "worker_stop_timeout_seconds": 25, "checkpoint_stop_timeout_seconds": 5.0,
    "ui_screenshot_desktop_width_pixels": 1440, "ui_screenshot_desktop_height_pixels": 900,
    "ui_screenshot_tablet_width_pixels": 820, "ui_screenshot_tablet_height_pixels": 1180,
    "ui_screenshot_phone_width_pixels": 390, "ui_screenshot_phone_height_pixels": 844,
}

SCANNED = ("chain/*.py", "bin/*")
NAME = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|max|min|tries|retry|retries|seconds|secs|minutes|days|hours|"
                  r"agents|slots|idle|strikes|reds|first|block|water|commits|sizes|interval|age|bytes|depth|pages|delay|grace|stale)",
                  re.IGNORECASE)
RETURN_NAME = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|max|min|tries|retry|retries|seconds|secs|minutes|days|hours|"
                         r"slots|idle|strikes|reds|first|block|water|commits|sizes|interval|bytes|depth|pages|delay|grace|stale)",
                         re.IGNORECASE)
RETURN_NAMES = {"agent_run_count", "agent_tokens", "codex_usage"}
TUNING_CONTEXT = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|tries|retry|retries|seconds|secs|minutes|days|hours|"
                            r"slots|idle|strikes|reds|interval|delay|stale)", re.IGNORECASE)
CALLS = {"sleep", "wait", "join", "result", "communicate", "settimeout", "nap"}


def _number(node, *, include_zero=False):
    """A literal number or arithmetic / tuple of them; named limits may be zero."""
    if isinstance(node, ast.UnaryOp):
        return _number(node.operand, include_zero=include_zero)
    if isinstance(node, ast.BinOp):
        return _number(node.left, include_zero=include_zero) and _number(node.right, include_zero=include_zero)
    if isinstance(node, (ast.Tuple, ast.List)):
        return bool(node.elts) and all(_number(e, include_zero=include_zero) for e in node.elts)
    return (isinstance(node, ast.Constant) and type(node.value) in (int, float)
            and (include_zero or node.value != 0))


def scan(source):
    """(line, "what=value") for every hardcoded count, cap, wait or time limit the source holds."""
    found = []

    def hit(node, what, value):
        found.append((node.lineno, f"{what}={ast.unparse(value)}"))

    def number_parts(node, *, include_zero=False):
        if _number(node, include_zero=include_zero):
            yield node
            return
        if isinstance(node, ast.Call):
            fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if fn == "get":
                return
        for child in ast.iter_child_nodes(node):
            yield from number_parts(child, include_zero=include_zero)

    def wrapped_number(node, *, include_zero=False):
        if not isinstance(node, ast.Call) or len(node.args) != 1 or node.keywords:
            return False
        arg = node.args[0]
        return (ast.unparse(node.func) != "range" and (
            _number(arg, include_zero=include_zero) or isinstance(arg, (ast.BoolOp, ast.IfExp))
            or wrapped_number(arg, include_zero=include_zero)
        ))

    def fallback_parts(node, *, include_zero=False, inside=False):
        if inside and _number(node, include_zero=include_zero):
            yield node
            return
        if isinstance(node, ast.BoolOp):
            children, inside = node.values, True
        elif isinstance(node, ast.IfExp):
            children, inside = (node.test, node.body, node.orelse), True
        elif wrapped_number(node, include_zero=include_zero):
            children, inside = node.args, True
        else:
            children = ast.iter_child_nodes(node)
        for child in children:
            yield from fallback_parts(child, include_zero=include_zero, inside=inside)

    def addends(node, *, include_zero=False):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            for operand in (node.left, node.right):
                if _number(operand, include_zero=include_zero):
                    yield operand
                else:
                    yield from addends(operand, include_zero=include_zero)
        else:
            yield from fallback_parts(node, include_zero=include_zero)

    def deadline_addends(node):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            for operand in (node.left, node.right):
                if _number(operand):
                    yield operand
                else:
                    yield from deadline_addends(operand)
        else:
            yield from number_parts(node)

    def uses_clock(node):
        return any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
            and child.func.value.id == "time"
            and child.func.attr in {"time", "monotonic"}
            for child in ast.walk(node)
        )

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and uses_clock(node):
            for addend in deadline_addends(node):
                hit(node, "deadline addend", addend)
        if isinstance(node, ast.Call):
            fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            text_join = (fn == "join" and isinstance(node.func, ast.Attribute)
                         and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str))
            for kw in node.keywords:
                if kw.arg and (NAME.search(kw.arg) or (kw.arg == "default" and fn == "add_argument")):
                    if _number(kw.value, include_zero=True):
                        hit(node, kw.arg, kw.value)
                    elif isinstance(kw.value, ast.Call) and TUNING_CONTEXT.search(kw.arg):
                        for value in number_parts(kw.value, include_zero=True):
                            hit(node, kw.arg, value)
                    else:
                        for value in fallback_parts(kw.value, include_zero=True):
                            hit(node, kw.arg, value)
            if fn in CALLS and node.args:
                if _number(node.args[0]):
                    hit(node, fn, node.args[0])
                elif not text_join:
                    for value in number_parts(node.args[0]):
                        hit(node, fn, value)
            if fn == "range" and node.args:
                values = ([node.args[-1]] if _number(node.args[-1], include_zero=True)
                          else fallback_parts(node.args[-1], include_zero=True))
                for value in values:
                    if ast.unparse(value) not in ("1", "2"):
                        hit(node, "range", value)
            if fn in ("min", "max"):
                for arg in node.args:
                    values = [arg] if _number(arg) else fallback_parts(arg)
                    for value in values:
                        if ast.unparse(value) not in ("1", "2", "3"):
                            hit(node, fn, value)
        elif isinstance(node, ast.Compare):
            if re.search(r"time|age|elapsed|since|tries|attempt|retr|count|deadline|monotonic|streak|rounds", ast.unparse(node), re.IGNORECASE):
                for side in [node.left, *node.comparators]:
                    values = [side] if _number(side) else fallback_parts(side)
                    for value in values:
                        if ast.unparse(value) not in ("1", "2"):
                            hit(node, "compare", value)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                name = getattr(target, "id", getattr(target, "attr", ""))
                if NAME.search(name):
                    if _number(node.value, include_zero=True):
                        hit(node, name, node.value)
                    elif (TUNING_CONTEXT.search(name) and isinstance(node.value, ast.Call)
                          and (node.value.func.attr if isinstance(node.value.func, ast.Attribute)
                               else getattr(node.value.func, "id", "")) not in {"get", "max", "min", "range"}):
                        for value in number_parts(node.value, include_zero=True):
                            hit(node, f"{name} addend", value)
                    else:
                        for addend in addends(node.value, include_zero=True):
                            hit(node, f"{name} addend", addend)
        elif isinstance(node, ast.AugAssign):
            name = getattr(node.target, "id", getattr(node.target, "attr", ""))
            if NAME.search(name):
                if _number(node.value, include_zero=True):
                    hit(node, name, node.value)
                else:
                    for value in fallback_parts(node.value, include_zero=True):
                        hit(node, f"{name} addend", value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            positional = a.posonlyargs + a.args
            pairs = list(zip(positional[len(positional) - len(a.defaults):], a.defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
            for arg, default in pairs:
                if default is not None and NAME.search(arg.arg):
                    if _number(default, include_zero=True):
                        hit(node, f"{node.name}({arg.arg})", default)
                    else:
                        for value in fallback_parts(default, include_zero=True):
                            hit(node, f"{node.name}({arg.arg})", value)
            if RETURN_NAME.search(node.name) or node.name in RETURN_NAMES:
                for child in ast.walk(node):
                    if isinstance(child, ast.Return) and child.value is not None:
                        if _number(child.value, include_zero=True):
                            hit(child, f"{node.name} return", child.value)
                        else:
                            for addend in addends(child.value, include_zero=True):
                                hit(child, f"{node.name} addend", addend)
    return found


CAS = "retries of one compare-and-swap or paged write, a protocol bound"
POLL = "a poll under 1 s"
STOP = "a process-stop wait of 3 s or less"
ALL_PAGES = "reads every page; the GitHub client refuses more than 1000"
PROXY = "runs alone inside the egress proxy container, which has no configuration"
STORED = "a fallback for a value the workflow configuration already sets"
FORMAT = "a fact about a protocol, a data format or a clock"
RULE = "a safety or validation rule"
CLI = "a default shown by the command's own --help and set per run"
# (file, "what=value"): why it stays in the code
FIXED = {}


def fixed(path, reason, *entries):
    FIXED.update({(path, entry): reason for entry in entries})


THREADS = "the 1-8 thread range the loop and both board pages share (#9)"
PAGES = "the fewest pages read; a higher scan limit setting raises it"
SENTINEL = "-1 is the no-limit marker"
TICK = "a short gap between looks, so STOP and new work are seen"
fixed("chain/agent_mailbox.py", RULE, "compare=4000")
fixed("chain/agent_scope.py", POLL, "sleep=0.05")
fixed("chain/config.py", "the [updates] interval has its own setting", "updates_check_interval_hours=6", "max=60")
fixed("chain/config.py", SENTINEL, "compare=-1")
fixed("chain/container_egress.py", STOP, "timeout=2")
fixed("chain/container_egress.py", POLL, "sleep=0.1")
fixed("chain/controlled_agent.py", POLL, "run(interval)=0.1", "run_registered(interval)=0.1")
fixed("chain/dependencies.py", FORMAT, "_MAX_VERSION_COMPONENT_DIGITS=4300", "maxsplit=1")
fixed("chain/dependencies.py", "how many package names a message shows", "compare=3")
fixed("chain/egress_proxy.py", PROXY, "TLS_RECORD_LIMIT=16384", "CLIENT_HELLO_TIMEOUT=10", "default=3128",
      "compare=1000", "settimeout=10", "settimeout=30", "blocked_log_count=1001")
fixed("chain/github.py", FORMAT, "EX_LIMITED=75", "max_pages=30")
fixed("chain/github.py", ALL_PAGES, "issue_dependency_counts(max_pages)=1000", "compare=1000")
fixed("chain/github.py", PAGES, "prs(max_pages)=10", "issues(max_pages)=10")
fixed("chain/merge_flow.py", PAGES, "max=10", "max_pages=10")
fixed("chain/procs.py", STOP, "timeout=2")
fixed("chain/recovery.py", POLL, "sleep=0.1", "min=0.1")
fixed("chain/recovery.py", FORMAT, "maxsplit=1")
fixed("chain/runners.py", STORED, "__init__(per_host_limit)=1")
fixed("chain/screenshot_quality.py", RULE, "screenshot_color_count(limit)=5", "compare=5")
fixed("chain/shared_authority.py", FORMAT, "GITHUB_RESET_SECONDS=3600", "GIT_TIMEOUT_RC=124")
fixed("chain/shared_authority.py", STORED, "__init__(heartbeat_interval_seconds)=900.0",
      "__init__(verify_delay_seconds)=10.0", "__init__(max_state_retries)=8")
fixed("chain/shared_authority.py", CAS, "range=3")
fixed("chain/shared_batch.py", CAS, "range=8")
fixed("chain/shared_capacity.py", CAS, "range=12")
fixed("chain/shared_checkpoint.py", STORED, "DEFAULT_MAX_FILE_BYTES=8 * 1024 * 1024", "DEFAULT_MAX_TOTAL_BYTES=64 * 1024 * 1024",
      "__init__(heartbeat_interval)=15 * 60", "__init__(checkpoint_interval)=15 * 60")
fixed("chain/shared_checkpoint.py", POLL, "__init__(poll_interval)=0.25")
fixed("chain/shared_checkpoint.py", CAS, "range=3")
fixed("chain/shared_checkpoint.py", FORMAT, "maxsplit=1")
fixed("chain/shared_config.py", FORMAT, "range=4")
fixed("chain/shared_environments.py", CAS, "range=12")
fixed("chain/shared_steps.py", ALL_PAGES, "max_pages=1000")
fixed("chain/shared_steps.py", FORMAT, "range=4")
fixed("chain/shared_worker.py", STORED, "_private_git_copy(max_file_bytes)=8 * 1024 * 1024",
      "_private_git_copy(max_total_bytes)=64 * 1024 * 1024", "isolated_command(max_file_bytes)=8 * 1024 * 1024",
      "isolated_command(max_total_bytes)=64 * 1024 * 1024", "__init__(max_file_bytes)=8 * 1024 * 1024",
      "__init__(max_total_bytes)=64 * 1024 * 1024")
fixed("chain/shared_worker.py", STOP, "timeout=3")
fixed("chain/shared_worker.py", POLL, "max=0.1", "timeout=0.1")
fixed("chain/spend_simulate.py", RULE, "MIN_SAMPLES=3", "compare=20")
fixed("chain/ui_shoot.py", "blank screenshot rule; the script runs alone under uv", "compare=5")
fixed("bin/pr-chain", ALL_PAGES, "max_pages=1000")
fixed("bin/pr-chain", PAGES, "max=10", "max=30")
fixed("bin/pr-chain", "GitHub REST page numbers start at one", "page=1")
fixed("bin/pr-chain", CLI, "default=1", "default=2", "default=5.0")
fixed("bin/pr-chain", POLL, "sleep=0.1")
fixed("bin/pr-chain", TICK, "sleep=1")
fixed("bin/pr-chain", FORMAT, "maxsplit=2", "compare=100")
fixed("bin/pr-chain", SENTINEL, "compare=-1")
fixed("bin/pr-chain", STOP, "timeout=2")
fixed("bin/pr-chain", THREADS, "min=8", "range=8")
fixed("bin/pr-chain-loop", TICK, "sleep=5", "sleep=2", "nap=5", "min=60")
fixed("bin/pr-chain-loop", THREADS, "min=8", "range=9")
fixed("bin/pr-chain-board", POLL, "sleep=0.8", "sleep=0.25")
fixed("bin/pr-chain-board", PAGES, "max_pages=10")
fixed("chain/chain_steps.py", "increments one redesign attempt", "tries addend=1")
fixed("chain/egress_proxy.py", "initializes or increments the blocked-message counter",
      "blocked_log_count=0", "blocked_log_count=1")
fixed("chain/github.py", "force a fresh read or reset the hourly counters", "max_age=0", "limited=0")
fixed("chain/report.py", "initializes an elapsed-time accumulator", "agent_secs=0.0")
fixed("chain/merge_flow.py", "GitHub merge result is an exit code",
      "land_window return=0", "land_window return=1", "land_window return=2")
fixed("chain/shared_checkpoint.py", STOP, "timeout=0")
fixed("chain/shared_steps.py", "force fresh GitHub state or round cooldown to the next second",
      "max_age=0", "build_error_retry_at addend=1", "deadline addend=1", "timeout=0")
fixed("bin/pr-chain", "a launch failure or dry result has zero elapsed seconds", "secs=0", "max_age=0")
fixed("bin/pr-chain", "an empty ledger has no agent runs or a retry count increments once",
      "agent_run_count return=0", "retries=1")
fixed("bin/pr-chain", "a batch land attempt increments once", "tries=1")
fixed("bin/pr-chain", "a malformed worker limit falls back to serial work", "resume_worker_limit return=1")
fixed("bin/pr-chain-board", "initializes or increments process and check counters", "agents=0", "agents=1", "wait=0")
fixed("bin/pr-chain-board", "a manual update check bypasses the automatic interval", "min_interval=0")
fixed("bin/pr-chain-board", "60 seconds allows a log timestamp just after midnight to resolve to yesterday",
      "deadline addend=60")
fixed("bin/pr-chain-board", TICK, "sleep=5")
fixed("bin/pr-chain-board", FORMAT, "compare=120", "min=23", "range=24")
fixed("bin/pr-chain-board", STOP, "timeout=3")
fixed("bin/pr-chain-board", THREADS, "min=8")
fixed("chain/chain_engine.py", SENTINEL, "limit_of addend=-1", "limits addend=-1")
fixed("chain/config.py", "workflow timeout sentinel, update-setting defaults, and seconds-per-hour conversion",
      "agent_timeout addend=-1", "agent_timeout addend=60", "raw_interval addend=6", "raw_minutes addend=20",
      "updates_drain_resume_minutes addend=1440", "updates_drain_resume_minutes addend=20")
fixed("chain/github.py", "HTTP status codes and an event counter", "_limit_answer addend=(403, 429)", "strikes addend=1")
fixed("chain/shared_capacity.py", SENTINEL, "max_focus addend=-1", "max_open_prs addend=-1")
fixed("chain/shared_steps.py", STORED, "max_hours addend=8", "delay_seconds=10")
fixed("chain/shared_steps.py", "lifecycle claim IDs use milliseconds", "stage addend=1000")
fixed("chain/shared_worker.py", POLL, "deadline addend=0.1")
fixed("bin/pr-chain", SENTINEL, "AGENT_TIMEOUT addend=-1", "agent_tokens addend=-1")
fixed("bin/pr-chain", "the Python suite gets three check-timeout allowances; other checks get one",
      "fold_timeout addend=3", "fold_timeout addend=1")
fixed("bin/pr-chain", STORED, "max_issues addend=5")
fixed("bin/pr-chain", "priority labels use their final digit and 9 means no priority", "min=-1", "min=[9]")
fixed("bin/pr-chain", "a large finite loop bound represents the configured no-limit drift sentinel", "range=10 ** 9")
fixed("bin/pr-chain", "a thread pool needs one worker when the candidate list is empty", "max_workers=1")
fixed("bin/pr-chain-board", "Codex usage reads capture group one", "codex_usage addend=1")
fixed("bin/pr-chain-board", "the result summary previews at most 80 characters", "first addend=80")
fixed("bin/pr-chain-board", "closed pull requests keep the newest 100 rows to bound detail reads (#353)",
      "max_pages=1", "limit=100")
fixed("bin/pr-chain-board", "cache age cannot be negative", "merges_age=0")
fixed("bin/pr-chain-board", "fallback for the existing [updates] interval setting", "interval addend=6 * 3600")
fixed("bin/pr-chain-loop", "the configured backoff doubles until its maximum", "backoff_secs addend=2")
fixed("bin/pr-chain-loop", "range endpoint includes the configured number of resume slots", "RESUME_SLOTS addend=1")
fixed("chain/chain_steps.py", "the redesign attempt counter starts at zero before it increments", "tries addend=0")
fixed("chain/config.py", "zero is valid for the existing update drain setting", "updates_drain_resume_minutes addend=0")
fixed("chain/github.py", "a rate-limit strike counter starts at zero", "strikes addend=0")
fixed("chain/report.py", "an elapsed-seconds accumulator starts at zero", "secs addend=0")
fixed("chain/shared_config.py", "zero is a valid existing update interval", "valid_interval addend=0")
fixed("chain/shared_steps.py", "zero means the workflow opens no issues, or initializes a retry counter",
      "max_issues addend=0", "retry_cap_hit addend=0")
fixed("chain/shared_steps.py", "seconds per hour and the existing exponential rest-backoff schedule",
      "deadline addend=3600", "deadline addend=2")
fixed("bin/pr-chain", "seconds per minute/hour and the existing exponential rest-backoff schedule",
      "deadline addend=60", "deadline addend=3600", "deadline addend=2", "deadline addend=1")
fixed("bin/pr-chain-loop", "a one-minute cap keeps STOP and rate-limit checks responsive", "nap=60")
fixed("bin/pr-chain", "zero initializes a call budget, wait, or remaining retry count",
      "CAPS addend=0", "caps addend=0", "review_wait addend=0", "retries_left addend=0", "max_issues addend=0")
fixed("bin/pr-chain", "local workers receive no container grace period", "controller_wait_timeout addend=0")
fixed("bin/pr-chain-board", "zero initializes a retry or stale-count value; the first line is indexed at zero and capped at 80 characters",
      "retry_capped addend=0", "first addend=0", "first addend=80", "stale_counts addend=0")
fixed("bin/pr-chain-loop", "zero is the initial retry backoff and waited-time value", "backoff_secs addend=0", "waited addend=0")


class EveryNumberIsASetting(unittest.TestCase):
    def test_source_holds_no_hidden_number(self):
        found, used = [], set()
        for pattern in SCANNED:
            for path in sorted(ROOT.glob(pattern)):
                if not path.is_file():
                    continue
                name = path.relative_to(ROOT).as_posix()
                for line, entry in scan(path.read_text(encoding="utf-8")):
                    if (name, entry) in FIXED:
                        used.add((name, entry))
                    else:
                        found.append(f"{name}:{line}: {entry}")
        self.assertEqual(found, [], "hardcoded: add a setting to config.TUNING, or a reason to FIXED")
        self.assertEqual(sorted(set(FIXED) - used), [], "FIXED entries that no longer match anything")

    def test_the_scan_sees_each_kind(self):
        source = ("X_CAP = 4\ndef f(timeout=9): time.sleep(7)\nrun(timeout=3 * 60)\n"
                  "def fold_timeout(): return sum(checks) + 120\nfor _ in range(6): pass\n"
                  "def wait_for_result(duration=0): return 0\n")
        self.assertEqual({entry for _, entry in scan(source)},
                         {"X_CAP=4", "f(timeout)=9", "sleep=7", "timeout=3 * 60",
                          "fold_timeout addend=120", "range=6", "wait_for_result(duration)=0",
                          "wait_for_result return=0"})

    def test_defaults_are_todays_values(self):
        self.assertEqual({name: row[0] for name, row in config.TUNING.items()}, DEFAULTS)
        for name, value in DEFAULTS.items():
            self.assertIs(type(config.TUNING[name][0]), type(value), name)

    def test_every_setting_is_read_by_the_code(self):
        text = "".join(path.read_text(encoding="utf-8") for pattern in SCANNED for path in ROOT.glob(pattern)
                      if path.is_file())
        read = set(re.findall(r"""\btune\(\s*["'](\w+)["']""", text))
        self.assertEqual(sorted(set(DEFAULTS) - read), [])


class ChangedValuesReachTheCode(unittest.TestCase):
    def resumed(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (12, 13, 14):
                state = work / "prs" / str(number) / "STATE.json"
                state.parent.mkdir(parents=True)
                state.write_text(json.dumps({"status": "WAITING-CI"}))
            started = []

            def run(_globals, number, _args, **_kwargs):
                started.append(number)
                return "IDLE"

            shared = pc.chain_engine.shared_steps
            with (patch.object(sys, "argv", ["pr-chain", *args]), patch.object(pc, "WORK", work),
                  patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                  patch.object(pc.CFG, "land_mode", "pr"), patch.object(pc, "backup_config"),
                  patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
                  patch.object(pc, "exclusion", return_value=None),
                  patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                  patch.object(pc, "resume_worker_limit", return_value=2),
                  patch.object(pc, "acquire_resume_worker_slot", side_effect=lambda _limit: SimpleNamespace(close=lambda: None)),
                  patch.object(shared, "init"), patch.object(shared, "remote_resume_candidates", return_value=[]),
                  patch.object(pc.chain_engine, "run", side_effect=run), patch("builtins.print")):
                pc.main()
            return sorted(started)

    def test_fold_timeout_floor_without_custom_merge_checks(self):
        with (patch.dict(config.CFG.tuning, {"fold_timeout_floor_seconds": 1200}),
              patch.object(pc.CFG, "merge_checks", [])):
            self.assertEqual(pc.fold_timeout(), 1200)

    def test_fold_timeout_overhead_is_tunable(self):
        with (patch.dict(config.CFG.tuning, {
                  "fold_timeout_floor_seconds": 1,
                  "fold_timeout_overhead_seconds": 20,
                  "merge_check_timeout_seconds": 10,
              }),
              patch.object(pc.CFG, "merge_checks", [{"name": "custom-check"}])):
            self.assertEqual(pc.fold_timeout(), 30)

    def test_ownership_wait_setting_reaches_supervisor(self):
        supervisor = shared_checkpoint.WorkerSupervisor(heartbeat=lambda: True)
        supervisor._thread = SimpleNamespace(is_alive=lambda: True)
        with (patch.dict(config.CFG.tuning, {"ownership_wait_seconds": 2}),
              patch.object(shared_checkpoint.time, "monotonic", side_effect=[10, 12, 100]) as monotonic,
              patch.object(supervisor._stop, "wait", return_value=False),
              self.assertRaises(shared_checkpoint.OwnershipLost)):
            supervisor.assert_owned()
        self.assertEqual(monotonic.call_count, 2)

    def test_pending_effect_poll_setting_reaches_wait(self):
        shared = pc.chain_engine.shared_steps
        latest = SimpleNamespace(record=SimpleNamespace(
            pending_effect={"kind": "stage-comment"}, generation="generation", run_id="run"))
        owner = SimpleNamespace(
            authority=SimpleNamespace(read=lambda _resource: latest), resource="resource",
            generation="generation", run_id="run", supervisor=None)
        waits = []
        with (patch.dict(config.CFG.tuning, {"pending_effect_poll_seconds": 0.25}),
              patch.object(shared.time, "monotonic", side_effect=[10, 10, 11]),
              patch.object(shared.time, "sleep", waits.append),
              patch.object(shared, "_reconcile_pending_effect", return_value=True)):
            self.assertTrue(shared._own_write_is_finished(SimpleNamespace(), owner, 1))
        self.assertEqual(waits, [0.25])

    def test_branch_update_wait_respects_nonmultiple_setting(self):
        info = {"isCrossRepository": True, "headRefOid": "old"}
        waits = []
        with (patch.dict(config.CFG.tuning, {"branch_update_wait_seconds": 6, "branch_update_poll_seconds": 4}),
              patch.object(pc, "fetch", return_value="main"),
              patch.object(pc, "branch_head", return_value="old"),
              patch.object(pc, "needs_main", return_value=True),
              patch.object(pc, "sh", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")),
              patch.object(pc, "pr_info", return_value=info), patch.object(pc, "ledger"),
              patch.object(pc.time, "sleep", waits.append), patch.object(pc, "DRY", False),
              self.assertRaises(RuntimeError) as raised):
            pc.fold(1, info)
        self.assertEqual(waits, [4, 2])
        self.assertIn("within 6 s", str(raised.exception))

    def test_resume_count(self):
        with patch.dict(config.CFG.tuning, {"resume_prs_per_pass": 2}):
            self.assertEqual(self.resumed("resume"), [12, 13])
            self.assertEqual(self.resumed("resume", "--count", "1"), [12])
        self.assertEqual(self.resumed("resume"), [12, 13, 14])

    def test_auto_count(self):
        for args, laps in ((["auto"], 3), (["auto", "--count", "2"], 2)):
            ran = []
            with (patch.dict(config.CFG.tuning, {"auto_prs_per_pass": 3}), patch.object(sys, "argv", ["pr-chain", *args]),
                  patch.object(pc, "DRY", False), patch.object(pc, "backup_config"), patch("builtins.print"),
                  patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
                  patch.object(pc, "_run_workflow", side_effect=lambda *a, ran=ran, **k: ran.append(1) or "DONE")):
                pc.main()
            self.assertEqual(len(ran), laps, args)

    def test_ci_poll_wait(self):
        waits = []
        with (patch.dict(config.CFG.tuning, {"ci_poll_seconds": 7}), patch.object(pc, "DRY", False),
              patch.object(pc, "pr_checks", side_effect=[OSError("x"), {"headRefOid": "new"}]),
              patch.object(pc.time, "sleep", waits.append)):
            self.assertEqual(pc.wait_ci(1, "old"), "HEAD-MOVED")
        self.assertEqual(waits, [7])

    def test_ci_poll_does_not_extend_configured_wait_deadline(self):
        clock, waits = [0], []

        def sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds

        with (patch.dict(config.CFG.tuning, {"ci_wait_minutes": 1, "ci_poll_seconds": 3600}),
              patch.object(pc, "DRY", False), patch.object(pc, "pr_checks", side_effect=OSError("offline")),
              patch.object(pc.time, "time", side_effect=lambda: clock[0]),
              patch.object(pc.time, "sleep", side_effect=sleep)):
            self.assertEqual(pc.wait_ci(1, "head"), "TIMEOUT")
        self.assertLessEqual(clock[0], 60, f"CI wait exceeded its configured deadline by sleeping {waits}")

    def test_command_time_limit(self):
        with patch.dict(config.CFG.tuning, {"command_timeout_seconds": 11}), patch.object(pc, "_spawn") as spawn:
            pc.sh("true")
        self.assertEqual(spawn.call_args.kwargs["timeout"], 11)

    def test_changed_ui_viewport_settings_reach_the_prompt(self):
        sizes = {
            "ui_screenshot_desktop_width_pixels": 1000,
            "ui_screenshot_desktop_height_pixels": 700,
            "ui_screenshot_tablet_width_pixels": 900,
            "ui_screenshot_tablet_height_pixels": 1100,
            "ui_screenshot_phone_width_pixels": 360,
            "ui_screenshot_phone_height_pixels": 780,
        }
        with patch.dict(config.CFG.tuning, sizes):
            self.assertEqual(pc.ui_viewports(), "desktop=1000x700,tablet=900x1100,phone=360x780")

    def test_environment_registry_settings_reach_normal_registration(self):
        shared = pc.chain_engine.shared_steps
        captured = {}
        ctx = SimpleNamespace(pc=SimpleNamespace(DRY=False, REPO="org/repo"),
                              shared=SimpleNamespace(workflow={}, config={}))
        with (patch.dict(config.CFG.tuning, {"environment_refresh_seconds": 120, "environment_stale_seconds": 300}),
              patch.object(config, "SHARED_PATHS", {"environments": Path("/tmp/env-registry.json")}),
              patch.object(shared, "_authority", return_value=SimpleNamespace(store="store")),
              patch.object(shared, "_run_identity", return_value=("environment", "run")),
              patch.object(shared, "checkpoint_config_version", return_value="fingerprint"),
              patch("shared_environments.register", side_effect=lambda *args, **kwargs: captured.update(kwargs))):
            shared._register_environment(ctx)
        self.assertEqual((captured["refresh_seconds"], captured["stale_after_seconds"]), (120, 300), captured)

    def test_environment_registry_keeps_workflow_heartbeat_when_not_tuned(self):
        shared = pc.chain_engine.shared_steps
        captured = {}
        ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, REPO="org/repo"),
            shared=SimpleNamespace(
                workflow={"parallel_services": {"heartbeat": {"interval_seconds": 120, "missed_before_stale": 2}}},
                config={"settings": {"repo": {"slug": "org/repo"}}, "workflow": {}},
            ),
        )
        with (patch.dict(config.CFG.tuning, {}, clear=True),
              patch.object(config, "SHARED_PATHS", {"environments": Path("/tmp/env-registry.json")}),
              patch.object(shared, "_authority", return_value=SimpleNamespace(store="store")),
              patch.object(shared, "_run_identity", return_value=("environment", "run")),
              patch("shared_environments.register", side_effect=lambda *args, **kwargs: captured.update(kwargs))):
            shared._register_environment(ctx)
        self.assertEqual((captured["refresh_seconds"], captured["stale_after_seconds"]), (120, 240), captured)

    def test_build_rest_max_hours_caps_both_rest_state_paths(self):
        head = "a" * 40
        limits = dict(pc.LIM, rest_hours_max=8)
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "STATE.json"
            state_path.write_text(json.dumps({"head": head, "rests": {head: 2}}))
            local = {}
            state_pc = SimpleNamespace(
                LIM=limits,
                state_path=lambda _pr: state_path,
                pr_info=lambda *_args, **_kwargs: {},
                branch_head=lambda _info: None,
                log=lambda _message: None,
            )
            ctx = SimpleNamespace(pr=1, head=head, prev=None, shared=SimpleNamespace(restored_state={}), pc=state_pc)
            with (patch.dict(config.CFG.tuning, {"build_rest_max_hours": 2}),
                  patch.object(pc, "LIM", limits), patch.object(pc, "state_path", lambda _pr: state_path),
                  patch.object(pc, "live_head", return_value=head), patch.object(pc, "set_state", side_effect=lambda _pr, **row: local.update(row)),
                  patch.object(pc, "chain_label"), patch.object(pc, "ledger"), patch.object(pc, "release"),
                  patch.object(pc, "cleanup_pr"), patch.object(pc, "DRY", True)):
                shared = pc.chain_engine.shared_steps._resting_state_fields(ctx)
                pc.die(1, "RESTING", "repeated failure")
        self.assertLess(shared["rest_until"] - time.time(), 3 * 3600)
        self.assertLess(local["rest_until"] - time.time(), 3 * 3600)


class Loading(unittest.TestCase):
    def load(self, tuning):
        cfg = config.Cfg()
        cfg.load({"tuning": tuning}, env={}, near=ROOT, fallback=ROOT)
        return cfg

    def test_value_is_kept(self):
        self.assertEqual(self.load({"ci_poll_seconds": 5, "ci_minutes_estimate": 9}).tuning,
                         {"ci_poll_seconds": 5, "ci_minutes_estimate": 9})

    def test_bad_values_are_refused_by_name(self):
        for name, value in (("ci_poll_seconds", "60"), ("ci_poll_seconds", True), ("ci_poll_seconds", 1.5),
                            ("ci_poll_seconds", -1), ("resume_prs_per_pass", -2), ("github_low_water_fraction", 2),
                            ("ci_minutes_estimate", float("nan")), ("no_such_setting", 1)):
            with self.assertRaises(SystemExit) as raised:
                self.load({name: value})
            message = str(raised.exception)
            self.assertIn(name, message)
            self.assertNotIn("\n", message)
        with self.assertRaises(SystemExit):
            self.load([1])

    def test_shared_json_configuration(self):
        settings = json.loads((Path(__file__).with_name("test-settings.json")).read_text())
        path = Path(fixture_config.make({**settings, "tuning": {"ci_poll_seconds": "soon"}}))
        with self.assertRaises(SystemExit) as raised:
            config._configure_manifest(path)
        self.assertIn("ci_poll_seconds", str(raised.exception))

    def test_fingerprint_ignores_tuning(self):
        from shared_steps import checkpoint_config_version

        manifest = {"settings": {"repo": {"slug": "a/b"}}, "workflow": {}}
        tuned = {"settings": {**manifest["settings"], "tuning": {"ci_poll_seconds": 5}}, "workflow": {}}
        empty = {"settings": {**manifest["settings"], "tuning": {}}, "workflow": {}}
        self.assertEqual(checkpoint_config_version(manifest), checkpoint_config_version(tuned))
        self.assertEqual(checkpoint_config_version(manifest), checkpoint_config_version(empty))


if __name__ == "__main__":
    unittest.main()
