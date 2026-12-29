"""#727: every count, cap, wait time and time limit is a named [tuning] setting, declared once in chain/config.py."""
import ast
import hashlib
import importlib
import importlib.machinery
import importlib.util
import inspect
import json
import os
import re
import shlex
import sys
import tempfile
import time
import unittest
from collections import Counter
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
    "git_retry_first_wait_seconds": 1, "git_retry_second_wait_seconds": 3, "timeline_retry_hours": 24,
    "label_retry_seconds": 3600, "lock_wait_seconds": 60.0, "heartbeat_retry_seconds": 30.0,
    "ownership_wait_seconds": 60.0, "pending_effect_poll_seconds": 1,
    "environment_refresh_seconds": 900, "environment_stale_seconds": 2700,
    "board_cache_seconds": 60, "board_detail_cache_seconds": 45, "board_list_cache_seconds": 90,
    "board_spend_cache_seconds": 600, "board_table_cache_seconds": 5, "board_pick_cache_seconds": 180,
    "board_stale_max_seconds": 600, "board_settled_checks_cache_seconds": 600,
    "price_table_max_age_seconds": 86400, "price_table_retry_seconds": 3600, "price_age_warning_days": 30,
    "git_timeout_seconds": 60, "git_push_timeout_seconds": 300, "command_timeout_seconds": 300,
    "gh_call_timeout_seconds": 300, "gh_quick_timeout_seconds": 30, "gh_auth_timeout_seconds": 20,
    "gh_api_timeout_seconds": 60, "gh_diff_timeout_seconds": 90, "gh_log_timeout_seconds": 120,
    "gh_slow_timeout_seconds": 180, "npm_install_timeout_seconds": 900, "node_check_timeout_seconds": 30,
    "quick_build_failure_seconds": 60, "process_term_grace_seconds": 30, "branch_update_wait_seconds": 60,
    "branch_update_poll_seconds": 5,
    "github_budget_poll_seconds": 60, "container_start_wait_seconds": 8, "container_probe_timeout_seconds": 1,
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
    "ui_screenshot_load_wait_milliseconds": 1500, "ui_screenshot_theme_wait_milliseconds": 300,
}

SCANNED = ("chain/*.py", "bin/*")
NAME = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|max|min|tries|retry|retries|seconds|secs|minutes|days|hours|"
                  r"agents|slots|idle|strikes|reds|first|block|water|commits|sizes|interval|age|bytes|depth|pages|delay|grace|stale|timer|after|later)",
                  re.IGNORECASE)
RETURN_NAME = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|max|min|tries|retry|retries|seconds|secs|minutes|days|hours|"
                         r"slots|idle|strikes|reds|first|block|water|commits|sizes|interval|bytes|depth|pages|delay|grace|stale|timer|after|later)",
                         re.IGNORECASE)
RETURN_NAMES = {"agent_run_count", "agent_tokens", "codex_usage"}
TUNING_CONTEXT = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|tries|retry|retries|seconds|secs|minutes|days|hours|"
                            r"slots|idle|strikes|reds|interval|delay|stale|timer|after|later)", re.IGNORECASE)
MAPPING_CONTEXT = re.compile(r"(deadline|duration|timeout|wait|ttl|cooldown|window|cap|limit|count|counts|tries|retry|retries|seconds|secs|minutes|days|hours|"
                              r"slots|idle|strikes|reds|interval|delay|stale|timer|after|later)", re.IGNORECASE)
POSITIONAL_TIME_CALL = re.compile(r"(?:^|_)(?:timeout|timer|wait_for|call_later|delay|after|later)(?:_|$)", re.IGNORECASE)
POSITIONAL_CAP_CALL = re.compile(r"pool|executor|semaphore|queue|barrier|limiter", re.IGNORECASE)
CALLS = {"sleep", "wait", "join", "result", "communicate", "settimeout", "nap"}
# Signatures of kit functions are read from their source so imported positional limits are checked too.
PROJECT_PARAMETER_CACHE = {}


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


def scan(source, *, include_context=False, scan_embedded=True):
    """Find hardcoded limits, optionally with a stable exact statement context."""
    found = []

    def hit(node, what, value):
        result = (node.lineno, f"{what}={ast.unparse(value)}")
        if include_context:
            result += (site_context(node),)
        found.append(result)

    def get_defaults(node):
        if not isinstance(node, ast.Call):
            return ()
        fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if fn != "get":
            return ()
        if len(node.args) > 1:
            return (node.args[-1],)
        return tuple(keyword.value for keyword in node.keywords if keyword.arg == "default")

    def numeric_conversion(node):
        if not isinstance(node, ast.Call) or not node.args:
            return False
        fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        return fn in {"int", "float"}

    def numeric_string(node, *, include_zero=False):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            return False
        try:
            value = float(node.value)
        except ValueError:
            try:
                value = int(node.value, 0)
            except ValueError:
                return False
        return include_zero or value != 0

    def number_parts(node, *, include_zero=False, coerced_strings=False, use_node=None, seen=None):
        seen = set() if seen is None else seen
        if _number(node, include_zero=include_zero):
            yield node
            return
        if coerced_strings and numeric_string(node, include_zero=include_zero):
            yield node
            return
        if isinstance(node, ast.Name) and use_node is not None:
            if node.id not in seen:
                for value, binding_node in assigned_values(node.id, use_node):
                    yield from number_parts(
                        value, include_zero=include_zero, coerced_strings=coerced_strings,
                        use_node=binding_node, seen=seen | {node.id},
                    )
            return
        if isinstance(node, ast.Subscript):
            yield from number_parts(
                node.value, include_zero=include_zero, coerced_strings=coerced_strings,
                use_node=use_node, seen=seen,
            )
            return
        if numeric_conversion(node):
            yield from number_parts(
                node.args[0], include_zero=include_zero, coerced_strings=True,
                use_node=use_node, seen=seen,
            )
            return
        if isinstance(node, ast.Call) and get_defaults(node):
            for default in get_defaults(node):
                yield from number_parts(
                    default, include_zero=include_zero, coerced_strings=coerced_strings,
                    use_node=use_node, seen=seen,
                )
            return
        for child in ast.iter_child_nodes(node):
            yield from number_parts(
                child, include_zero=include_zero, coerced_strings=coerced_strings,
                use_node=use_node, seen=seen,
            )

    def wrapped_number(node, *, include_zero=False):
        if not isinstance(node, ast.Call) or len(node.args) != 1 or node.keywords:
            return False
        arg = node.args[0]
        return (ast.unparse(node.func) != "range" and (
            _number(arg, include_zero=include_zero) or isinstance(arg, (ast.BoolOp, ast.IfExp))
            or wrapped_number(arg, include_zero=include_zero)
        ))

    def fallback_parts(node, *, include_zero=False, inside=False, scan_get_defaults=False,
                       scan_arithmetic_factors=False, coerced_strings=False, use_node=None, seen=None):
        seen = set() if seen is None else seen
        coerced_strings = coerced_strings or scan_get_defaults
        if isinstance(node, ast.Name) and use_node is not None:
            yield from number_parts(
                node, include_zero=include_zero, coerced_strings=coerced_strings,
                use_node=use_node, seen=seen,
            )
            return
        if inside and _number(node, include_zero=include_zero):
            yield node
            return
        if coerced_strings and numeric_string(node, include_zero=include_zero):
            yield node
            return
        if isinstance(node, ast.BoolOp):
            children, inside = node.values, True
        elif isinstance(node, ast.IfExp):
            children, inside = (node.test, node.body, node.orelse), True
        elif isinstance(node, ast.Dict) and scan_get_defaults:
            children, inside = (value for value in node.values if value is not None), True
        elif isinstance(node, ast.BinOp) and scan_arithmetic_factors:
            children, inside = (node.left, node.right), True
        elif numeric_conversion(node):
            if numeric_string(node.args[0], include_zero=include_zero):
                children, inside = (node.args[0],), True
            else:
                children = ast.iter_child_nodes(node)
            coerced_strings = True
        elif wrapped_number(node, include_zero=include_zero):
            children, inside = node.args, True
        elif scan_get_defaults and get_defaults(node):
            children, inside = get_defaults(node), True
        else:
            children = ast.iter_child_nodes(node)
        for child in children:
            yield from fallback_parts(
                child, include_zero=include_zero, inside=inside, scan_get_defaults=scan_get_defaults,
                scan_arithmetic_factors=scan_arithmetic_factors, coerced_strings=coerced_strings,
                use_node=use_node, seen=seen,
            )

    def addends(node, *, include_zero=False, scan_get_defaults=False, scan_arithmetic_factors=False,
                use_node=None):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            for operand in (node.left, node.right):
                if _number(operand, include_zero=include_zero):
                    yield operand
                else:
                    yield from addends(
                        operand, include_zero=include_zero, scan_get_defaults=scan_get_defaults,
                        scan_arithmetic_factors=scan_arithmetic_factors, use_node=use_node,
                    )
        else:
            yield from fallback_parts(
                node, include_zero=include_zero, scan_get_defaults=scan_get_defaults,
                scan_arithmetic_factors=scan_arithmetic_factors, use_node=use_node,
            )

    def deadline_addends(node, *, use_node=None):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            for operand in (node.left, node.right):
                if _number(operand):
                    yield operand
                else:
                    yield from deadline_addends(
                        operand, use_node=use_node if isinstance(operand, ast.Name) else None,
                    )
        else:
            yield from number_parts(
                node, coerced_strings=True, use_node=use_node if isinstance(node, ast.Name) else None,
            )

    def uses_clock(node):
        return any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
            and child.func.value.id == "time"
            and child.func.attr in {"time", "monotonic"}
            for child in ast.walk(node)
        )

    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def site_context(node):
        scopes = [node.name] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else []
        statement = node if isinstance(node, ast.stmt) else None
        current = node
        while current in parents:
            current = parents[current]
            if statement is None and isinstance(current, ast.stmt):
                statement = current
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scopes.append(current.name)
        scope = ".".join(reversed(scopes)) or "<module>"
        anchor = ast.dump(statement or node, include_attributes=False)
        # Python 3.15 omits load contexts in ast.dump; 3.14 still prints them.
        anchor = re.sub(r"(?:, )?ctx=Load\(\)", "", anchor)
        position = statement or node
        return f"{scope}|{hashlib.sha256(anchor.encode()).hexdigest()[:12]}|{position.lineno}:{position.col_offset}"

    local_parameters = {}
    local_definitions = {}
    for definition in ast.walk(tree):
        if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = definition.args.posonlyargs + definition.args.args
            local_parameters[definition.name] = tuple(argument.arg for argument in args)
            local_definitions[definition.name] = definition

    local_calls = {}
    for call in ast.walk(tree):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id in local_definitions):
            local_calls.setdefault(local_definitions[call.func.id], []).append(call)

    def local_arguments(call, definition):
        parameters = local_parameters.get(definition.name, ())
        values = dict(zip(parameters, call.args))
        values.update({keyword.arg: keyword.value for keyword in call.keywords if keyword.arg in parameters})
        return values

    modules, symbols, aliases = {}, {}, {}
    for statement in ast.walk(tree):
        if isinstance(statement, ast.Import):
            for imported in statement.names:
                bound = imported.asname or imported.name.split(".")[0]
                modules[bound] = imported.name if imported.asname else imported.name.split(".")[0]
        elif isinstance(statement, ast.ImportFrom) and statement.level == 0 and statement.module:
            for imported in statement.names:
                if imported.name != "*":
                    symbols[imported.asname or imported.name] = f"{statement.module}.{imported.name}"
        elif isinstance(statement, ast.ImportFrom) and statement.level:
            for imported in statement.names:
                if imported.name != "*":
                    symbols[imported.asname or imported.name] = (
                        f"{statement.module}.{imported.name}" if statement.module else imported.name
                    )

    def qualified_name(node):
        if isinstance(node, ast.Name):
            return symbols.get(node.id, modules.get(node.id, aliases.get(node.id)))
        if isinstance(node, ast.Attribute):
            base = qualified_name(node.value)
            return f"{base}.{node.attr}" if base else None
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)):
            base = qualified_name(node.args[0])
            return f"{base}.{node.args[1].value}" if base else None
        return None

    assignments = [node for node in ast.walk(tree) if isinstance(node, (ast.Assign, ast.AnnAssign))]

    scope_types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

    def scope_chain(node):
        current = parents.get(node) if isinstance(node, scope_types) else node
        scopes = []
        while current in parents:
            current = parents[current]
            if isinstance(current, scope_types):
                scopes.append(current)
        return scopes

    def target_names(target):
        if isinstance(target, ast.Name):
            yield target.id
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                yield from target_names(item)

    assignment_values = {}
    for assignment in assignments:
        value = assignment.value
        if value is None:
            continue
        scope = next(iter(scope_chain(assignment)), None)
        targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
        for target in targets:
            for name in target_names(target):
                assignment_values.setdefault((scope, name), []).append((assignment, value))

    function_parameters = {}
    for definition in ast.walk(tree):
        if not isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        args = definition.args
        positional = args.posonlyargs + args.args
        names = {argument.arg for argument in positional + args.kwonlyargs}
        if args.vararg:
            names.add(args.vararg.arg)
        if args.kwarg:
            names.add(args.kwarg.arg)
        function_parameters[definition] = names
        pairs = list(zip(positional[len(positional) - len(args.defaults):], args.defaults))
        pairs.extend(zip(args.kwonlyargs, args.kw_defaults))
        for argument, default in pairs:
            if default is not None:
                assignment_values.setdefault((definition, argument.arg), []).append((definition, default))

    def numeric_alias_expression(node):
        if _number(node, include_zero=True) or numeric_string(node, include_zero=True) or isinstance(node, ast.Name):
            return True
        if isinstance(node, ast.UnaryOp):
            return numeric_alias_expression(node.operand)
        if isinstance(node, ast.BinOp):
            return numeric_alias_expression(node.left) and numeric_alias_expression(node.right)
        if isinstance(node, ast.BoolOp):
            return all(numeric_alias_expression(value) for value in node.values)
        if isinstance(node, ast.IfExp):
            return numeric_alias_expression(node.body) and numeric_alias_expression(node.orelse)
        if not isinstance(node, ast.Call):
            return False
        fn = getattr(node.func, "id", getattr(node.func, "attr", ""))
        if fn == "get" or uses_clock(node):
            return False
        if fn in {"int", "float", "str"} and len(node.args) == 1 and not node.keywords:
            return numeric_alias_expression(node.args[0])
        values = [*node.args, *(keyword.value for keyword in node.keywords)]
        return bool(values) and all(
            isinstance(value, ast.Constant)
            and (type(value.value) in (int, float) or numeric_string(value, include_zero=True))
            for value in values
        )

    def already_scanned_binding(name, value):
        return bool(NAME.search(name)) and any(
            _number(child, include_zero=True) or numeric_string(child, include_zero=True)
            for child in ast.walk(value)
        )

    def assigned_values(name, use_node):
        scopes = scope_chain(use_node)
        for depth, scope in enumerate(scopes):
            if isinstance(scope, ast.ClassDef) and any(
                isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                for parent in scopes[:depth]
            ):
                continue
            bindings = assignment_values.get((scope, name), ())
            parameter = name in function_parameters.get(scope, ())
            if bindings:
                if depth == 0:
                    eligible = tuple(
                        (assignment, value) for assignment, value in bindings
                        if assignment.lineno <= use_node.lineno
                    )
                else:
                    eligible = tuple(bindings)
                if eligible:
                    latest_line = max(assignment.lineno for assignment, _ in eligible)
                    eligible = tuple(
                        (assignment, value) for assignment, value in eligible
                        if assignment.lineno == latest_line and numeric_alias_expression(value)
                        and not already_scanned_binding(name, value) and not uses_clock(value)
                    )
                    return [(value, assignment) for assignment, value in eligible]
                return []
            if parameter:
                if not TUNING_CONTEXT.search(name):
                    values = [
                        (argument, call)
                        for call in local_calls.get(scope, ())
                        if (argument := local_arguments(call, scope).get(name)) is not None
                        and numeric_alias_expression(argument)
                    ]
                    if values:
                        return values
                return []

        bindings = assignment_values.get((None, name), ())
        eligible = tuple(
            (assignment, value) for assignment, value in bindings
            if scopes or assignment.lineno <= use_node.lineno
        )
        if not eligible:
            return []
        latest_line = max(assignment.lineno for assignment, _ in eligible)
        return [
            (value, assignment) for assignment, value in eligible
            if assignment.lineno == latest_line and numeric_alias_expression(value)
            and not already_scanned_binding(name, value) and not uses_clock(value)
        ]

    command_values = {}
    for assignment in assignments:
        targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
        for target in targets:
            if isinstance(target, ast.Name):
                command_values[target.id] = assignment.value

    unknown_command_value = object()
    command_events = {}
    command_names = {}
    for node in ast.walk(tree):
        scope = next(iter(scope_chain(node)), None)
        names = ()
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = tuple(name for target in targets for name in target_names(target))
            names += tuple(
                target.value.id for target in targets
                if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
            )
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            names = (node.target.id,)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and isinstance(node.func.value, ast.Name) and node.func.attr in {"append", "extend", "insert"}):
            names = (node.func.value.id,)
        if names:
            command_events.setdefault(scope, []).append(node)
            command_names.setdefault(scope, set()).update(names)
    for events in command_events.values():
        events.sort(key=lambda event: (event.lineno, event.col_offset))

    command_state_cache = {}

    def conditional_command_event(event, scope):
        current = event
        while current is not None and current is not scope:
            if isinstance(current, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.Match)):
                return True
            current = parents.get(current)
        return False

    def merge_command_values(old, new):
        if isinstance(old, list) and isinstance(new, (list, tuple)):
            return old + list(new)
        if isinstance(old, tuple) and isinstance(new, (list, tuple)):
            return old + tuple(new)
        if isinstance(old, str) and isinstance(new, str):
            return f"{old} {new}"
        if old is unknown_command_value:
            return new
        if new is unknown_command_value:
            return old
        return unknown_command_value

    def static_slice(node, values):
        if not isinstance(node, ast.Slice):
            return static_command_value(node, values)
        parts = [static_command_value(part, values) if part is not None else None
                 for part in (node.lower, node.upper, node.step)]
        if any(part is not None and type(part) is not int for part in parts):
            return unknown_command_value
        return slice(*parts)

    def static_command_value(node, values):
        if isinstance(node, ast.Constant) and type(node.value) in (str, int, float):
            return node.value
        if isinstance(node, ast.Name):
            return values.get(node.id, unknown_command_value)
        if isinstance(node, ast.Starred):
            return static_command_value(node.value, values)
        if isinstance(node, (ast.List, ast.Tuple)):
            result = []
            for item in node.elts:
                value = static_command_value(item.value if isinstance(item, ast.Starred) else item, values)
                if isinstance(item, ast.Starred) and isinstance(value, (list, tuple)):
                    result.extend(value)
                else:
                    result.append(value)
            return tuple(result) if isinstance(node, ast.Tuple) else result
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = static_command_value(node.left, values), static_command_value(node.right, values)
            if type(left) is type(right) and type(left) in (str, list, tuple):
                return left + right
            return unknown_command_value
        if isinstance(node, ast.IfExp):
            return merge_command_values(
                static_command_value(node.body, values), static_command_value(node.orelse, values),
            )
        if isinstance(node, ast.BoolOp):
            result = unknown_command_value
            for value_node in node.values:
                result = merge_command_values(result, static_command_value(value_node, values))
            return result
        if isinstance(node, ast.JoinedStr):
            parts = []
            for item in node.values:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    parts.append(item.value)
                elif isinstance(item, ast.FormattedValue):
                    value = static_command_value(item.value, values)
                    if value is unknown_command_value:
                        return unknown_command_value
                    parts.append(str(value))
                else:
                    return unknown_command_value
            return "".join(parts)
        if isinstance(node, ast.Call) and not node.keywords:
            fn = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if isinstance(node.func, ast.Attribute) and node.func.attr == "copy" and not node.args:
                value = static_command_value(node.func.value, values)
                if isinstance(value, list):
                    return value.copy()
                if isinstance(value, tuple):
                    return value
                return unknown_command_value
            if isinstance(node.func, ast.Name) and node.func.id in {"list", "tuple"} and len(node.args) == 1:
                value = static_command_value(node.args[0], values)
                if isinstance(value, (list, tuple)):
                    return list(value) if node.func.id == "list" else tuple(value)
                return unknown_command_value
            if fn in {"str", "int", "float"} and len(node.args) == 1:
                value = static_command_value(node.args[0], values)
                if value is unknown_command_value:
                    return unknown_command_value
                try:
                    return {"str": str, "int": int, "float": float}[fn](value)
                except (TypeError, ValueError, OverflowError):
                    return unknown_command_value
            if ast.unparse(node.func) == "shlex.split" and len(node.args) == 1:
                value = static_command_value(node.args[0], values)
                return shlex.split(value) if isinstance(value, str) else unknown_command_value
            if isinstance(node.func, ast.Attribute) and node.func.attr == "split" and not node.args:
                value = static_command_value(node.func.value, values)
                return value.split() if isinstance(value, str) else unknown_command_value
        return unknown_command_value

    def command_state_before(use_node, scope, parameter_values=None):
        key = (scope, use_node.lineno, use_node.col_offset)
        if not parameter_values and key in command_state_cache:
            return command_state_cache[key]
        values = {name: value for name, value in (parameter_values or {}).items()
                  if name in function_parameters.get(scope, ())}
        for event in command_events.get(scope, ()):
            if (event.lineno, event.col_offset) >= (use_node.lineno, use_node.col_offset):
                break
            if isinstance(event, (ast.Assign, ast.AnnAssign)):
                targets = event.targets if isinstance(event, ast.Assign) else [event.target]
                value = static_command_value(event.value, values) if event.value is not None else unknown_command_value
                for target in targets:
                    if isinstance(target, ast.Name):
                        old = values.get(target.id, unknown_command_value)
                        values[target.id] = (merge_command_values(old, value)
                                             if conditional_command_event(event, scope) else value)
                    elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
                        name = target.value.id
                        old = values.get(name, unknown_command_value)
                        index = static_slice(target.slice, values)
                        if isinstance(old, list) and index is not unknown_command_value:
                            try:
                                if isinstance(index, slice) and isinstance(value, (list, tuple)):
                                    old[index] = list(value)
                                elif type(index) is int:
                                    old[index] = value
                                else:
                                    values[name] = unknown_command_value
                            except (IndexError, TypeError, ValueError):
                                values[name] = unknown_command_value
                        else:
                            values[name] = unknown_command_value
            elif isinstance(event, ast.AugAssign) and isinstance(event.target, ast.Name):
                name = event.target.id
                old, new = values.get(name, unknown_command_value), static_command_value(event.value, values)
                if isinstance(event.op, ast.Add) and isinstance(old, list) and isinstance(new, (list, tuple)):
                    old.extend(new)
                elif isinstance(event.op, ast.Add) and isinstance(old, str) and isinstance(new, str):
                    values[name] = old + new
                else:
                    values[name] = unknown_command_value
            elif isinstance(event, ast.Call):
                name = event.func.value.id
                old = values.get(name, unknown_command_value)
                args = [static_command_value(arg, values) for arg in event.args]
                if not isinstance(old, list) or event.keywords:
                    values[name] = unknown_command_value
                elif event.func.attr == "append" and len(args) == 1:
                    old.append(args[0])
                elif event.func.attr == "extend" and len(args) == 1 and isinstance(args[0], (list, tuple)):
                    old.extend(args[0])
                elif event.func.attr == "insert" and len(args) == 2 and type(args[0]) is int:
                    old.insert(args[0], args[1])
                else:
                    values[name] = unknown_command_value
        if not parameter_values:
            command_state_cache[key] = values
        return values

    def command_values_before(use_node, parameter_values=None):
        scopes = [*scope_chain(use_node), None]
        values = {}
        for scope in reversed(scopes):
            state = command_state_before(use_node, scope, parameter_values)
            for name in command_names.get(scope, ()):
                values[name] = state.get(name, unknown_command_value)
            for name in function_parameters.get(scope, ()):
                values.setdefault(name, unknown_command_value)
            values.update(state)
        return values

    wrapper_parameter_cache = {}

    def wrapper_parameter_contexts(use_node, seen=None):
        seen = set() if seen is None else seen
        definition = next((scope for scope in scope_chain(use_node)
                           if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
        if definition is None or definition in seen:
            return ({},)
        if definition in wrapper_parameter_cache:
            return wrapper_parameter_cache[definition]
        calls = local_calls.get(definition, ())
        contexts = []
        for call in calls:
            for outer_values in wrapper_parameter_contexts(call, seen | {definition}):
                caller_values = command_values_before(call, outer_values)
                bound = {}
                for name, argument in local_arguments(call, definition).items():
                    value = static_command_value(argument, caller_values)
                    if type(value) in (int, float):
                        bound[name] = value
                if bound:
                    contexts.append({**outer_values, **bound})
        result = tuple(contexts) or ({},)
        wrapper_parameter_cache[definition] = result
        return result

    for _ in range(len(assignments) + 1):
        changed = False
        for assignment in assignments:
            qualified = qualified_name(assignment.value)
            if not qualified and isinstance(assignment.value, ast.Call):
                constructor = qualified_name(assignment.value.func)
                if constructor and constructor.rsplit(".", 1)[-1][:1].isupper():
                    qualified = f"{constructor}.__instance__"
            if not qualified:
                continue
            targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
            for target in targets:
                if isinstance(target, ast.Name) and aliases.get(target.id) != qualified:
                    aliases[target.id] = qualified
                    changed = True
        if not changed:
            break

    def project_parameters(qualified):
        bound = ".__instance__." in qualified
        qualified = qualified.replace(".__instance__", "")
        parts = qualified.split(".")
        if parts[0] == "chain":
            parts = parts[1:]
        if len(parts) < 2:
            return ()
        module = parts[0]
        cache_key = (ROOT, module)
        if cache_key not in PROJECT_PARAMETER_CACHE:
            module_path = ROOT / "chain" / f"{module}.py"
            definitions = {}
            if module_path.is_file():
                module_tree = ast.parse(module_path.read_text(encoding="utf-8"))
                for definition in module_tree.body:
                    if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        parameters = definition.args.posonlyargs + definition.args.args
                        definitions[definition.name] = tuple(parameter.arg for parameter in parameters)
                    elif isinstance(definition, ast.ClassDef):
                        for method in definition.body:
                            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                parameters = method.args.posonlyargs + method.args.args
                                names = tuple(parameter.arg for parameter in parameters)
                                if method.name == "__init__":
                                    definitions[definition.name] = names[1:] if names else ()
                                definitions[f"{definition.name}.{method.name}"] = names
            PROJECT_PARAMETER_CACHE[cache_key] = definitions
        definitions = PROJECT_PARAMETER_CACHE[cache_key]
        parameters = definitions.get(".".join(parts[1:]), ())
        if bound and parameters and parameters[0] in {"self", "cls"}:
            return parameters[1:]
        return parameters

    def positional_parameters(func):
        if isinstance(func, ast.Name) and func.id in local_parameters:
            return local_parameters[func.id]
        if isinstance(func, ast.Attribute) and func.attr in local_parameters:
            parameters = local_parameters[func.attr]
            return parameters[1:] if parameters and parameters[0] in {"self", "cls"} else parameters
        qualified = qualified_name(func)
        if not qualified:
            return ()
        parts = qualified.split(".")
        for split_at in range(len(parts) - 1, 0, -1):
            module_name = ".".join(parts[:split_at])
            if module_name.split(".", 1)[0] not in sys.stdlib_module_names:
                continue
            try:
                obj = importlib.import_module(module_name)
                for part in parts[split_at:]:
                    obj = getattr(obj, part)
                signature = inspect.signature(obj)
            except (AttributeError, ImportError, TypeError, ValueError):
                continue
            return tuple(
                parameter.name for parameter in signature.parameters.values()
                if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
        return project_parameters(qualified)

    def literal_text(node, seen=None):
        seen = set() if seen is None else seen
        if isinstance(node, ast.Constant) and type(node.value) in (str, int, float):
            return str(node.value)
        if isinstance(node, ast.Name) and node.id in command_values and node.id not in seen:
            return literal_text(command_values[node.id], seen | {node.id})
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    parts.append(value.value)
                elif isinstance(value, ast.FormattedValue):
                    part = literal_text(value.value, seen)
                    if part is None:
                        return None
                    parts.append(part)
                else:
                    return None
            return "".join(parts)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in {"str", "int", "float"} and len(node.args) == 1 and not node.keywords):
            return literal_text(node.args[0], seen)
        if isinstance(node, ast.Call) and not node.keywords:
            if node.args and ast.unparse(node.func) == "shlex.split":
                return literal_text(node.args[0], seen)
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "split"
                    and not node.args):
                return literal_text(node.func.value, seen)
        return None

    def command_is_bound(name, use_node):
        return any(
            name in command_names.get(scope, ()) or name in function_parameters.get(scope, ())
            for scope in (*scope_chain(use_node), None)
        )

    def command_words(node, seen=None, *, use_node=None, split_text=True, parameter_values=None):
        seen = set() if seen is None else seen
        if use_node is not None:
            value = static_command_value(node, command_values_before(use_node, parameter_values))
            if isinstance(value, (list, tuple)):
                words = [str(item) if type(item) in (str, int, float) else None for item in value]
            elif type(value) in (str, int, float):
                try:
                    words = shlex.split(str(value)) if split_text else [str(value)]
                except ValueError:
                    return []
            elif isinstance(node, ast.Name) and command_is_bound(node.id, use_node):
                return []
            else:
                words = None
            if words is not None:
                index = 0
                while index + 1 < len(words):
                    if words[index] in {"-c", "-e", "--command"} and words[index + 1]:
                        try:
                            nested = shlex.split(words[index + 1])
                        except ValueError:
                            nested = []
                        words[index + 1:index + 2] = nested
                    index += 1
                return words
        if isinstance(node, ast.Name) and node.id in command_values and node.id not in seen:
            return command_words(command_values[node.id], seen | {node.id})
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            words = command_words(node.left, seen) + command_words(node.right, seen)
        elif isinstance(node, (ast.List, ast.Tuple)):
            words = []
            for value in node.elts:
                if isinstance(value, ast.Starred):
                    words.extend(command_words(value.value, seen))
                else:
                    words.append(literal_text(value, seen))
        else:
            text = literal_text(node, seen)
            if text is None:
                return []
            try:
                words = shlex.split(text)
            except ValueError:
                return []
        index = 0
        while index + 1 < len(words):
            if words[index] in {"-c", "-e", "--command"} and words[index + 1]:
                try:
                    nested = shlex.split(words[index + 1])
                except ValueError:
                    nested = []
                words[index + 1:index + 2] = nested
            index += 1
        return words

    def is_argv_command(node, seen=None, *, use_node=None, parameter_values=None):
        seen = set() if seen is None else seen
        if use_node is not None:
            value = static_command_value(node, command_values_before(use_node, parameter_values))
            if isinstance(value, (list, tuple)):
                return True
            if isinstance(node, ast.Name) and command_is_bound(node.id, use_node):
                return False
        if isinstance(node, (ast.List, ast.Tuple)):
            return True
        if isinstance(node, ast.Name) and node.id in command_values and node.id not in seen:
            return is_argv_command(command_values[node.id], seen | {node.id})
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return is_argv_command(node.left, seen) and is_argv_command(node.right, seen)
        if isinstance(node, ast.Call) and node.args and not node.keywords:
            return (ast.unparse(node.func) == "shlex.split"
                    or isinstance(node.func, ast.Attribute) and node.func.attr == "split")
        return False

    shell_calls = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput",
                   "asyncio.create_subprocess_shell"}
    argv_calls = {"subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call",
                  "subprocess.check_output"}
    duration = re.compile(r"^(?:\d+(?:\.\d*)?|\.\d+)(?:ms|s|m|h|d)?$", re.IGNORECASE)
    option = re.compile(
        r"^-{1,2}([\w-]*(?:timeout|(?:max|connect|read|write|request|total)-time|wait|sleep|delay|interval|after|time-limit)[\w-]*)$",
        re.IGNORECASE,
    )
    option_value = re.compile(
        r"^-{1,2}([\w-]*(?:timeout|(?:max|connect|read|write|request|total)-time|wait|sleep|delay|interval|after|time-limit)[\w-]*)="
        r"((?:\d+(?:\.\d*)?|\.\d+)(?:ms|s|m|h|d)?)$", re.IGNORECASE,
    )

    def executable_limits(call, callee, parameter_values=None):
        if not call.args:
            return ()
        if callee in shell_calls:
            words = command_words(call.args[0], use_node=call, parameter_values=parameter_values)
        elif callee in argv_calls:
            command = call.args[0]
            shell = any(keyword.arg == "shell" and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True for keyword in call.keywords)
            if is_argv_command(command, use_node=call, parameter_values=parameter_values) or shell:
                words = command_words(command, use_node=call, parameter_values=parameter_values)
            else:
                words = []
        elif callee == "asyncio.create_subprocess_exec":
            words = []
            for argument in call.args:
                words.extend(command_words(argument, use_node=call, split_text=False,
                                           parameter_values=parameter_values))
        else:
            words = []
            for argument in call.args:
                if is_argv_command(argument, use_node=call, parameter_values=parameter_values):
                    words.extend(command_words(argument, use_node=call, parameter_values=parameter_values))
                else:
                    text = literal_text(argument)
                    if text is not None:
                        try:
                            words.extend(shlex.split(text))
                        except ValueError:
                            continue

        found_limits = []
        for index, word in enumerate(words):
            if not word:
                continue
            match = option_value.fullmatch(word)
            if match:
                found_limits.append((match.group(1).lstrip("-"), match.group(2)))
                continue
            match = option.fullmatch(word)
            if match and index + 1 < len(words) and words[index + 1] and duration.fullmatch(words[index + 1]):
                found_limits.append((match.group(1).lstrip("-"), words[index + 1]))
                continue
            command = Path(word).name.lower()
            if command in {"timeout", "gtimeout"}:
                index_after = index + 1
                while index_after < len(words):
                    value = words[index_after]
                    if value in {"-k", "--kill-after", "-s", "--signal"}:
                        index_after += 2
                    elif value and value.startswith("-"):
                        index_after += 1
                    elif value and duration.fullmatch(value):
                        found_limits.append((command, value))
                        break
                    else:
                        break
            elif command == "sleep":
                for value in words[index + 1:]:
                    if value and duration.fullmatch(value):
                        found_limits.append((command, value))
                        break
        return found_limits

    def hit_text(node, what, value):
        result = (node.lineno, f"{what}={value}")
        if include_context:
            result += (site_context(node),)
        found.append(result)

    tuning_values = set()
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
        if any(isinstance(target, ast.Name) and target.id == "TUNING" for target in targets) and statement.value is not None:
            tuning_values.update(ast.walk(statement.value))
    for node in ast.walk(tree):
        if node in tuning_values:
            continue
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and isinstance(key.value, str) and MAPPING_CONTEXT.search(key.value)
                        and value is not None):
                    for number in number_parts(
                        value, include_zero=True, coerced_strings=True,
                        use_node=node if isinstance(value, ast.Name) else None,
                    ):
                        hit(node, key.value, number)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and uses_clock(node):
            for addend in deadline_addends(node, use_node=node):
                hit(node, "deadline addend", addend)
        if isinstance(node, ast.Call):
            fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            qualified = qualified_name(node.func)
            callee = qualified or fn
            executable_name = qualified or (
                f"{node.func.value.id}.{fn}"
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) else fn
            )
            for parameter_values in wrapper_parameter_contexts(node):
                for what, value in executable_limits(node, executable_name, parameter_values):
                    hit_text(node, what, value)
            positional_cap_call = bool(POSITIONAL_CAP_CALL.search(callee))
            text_join = (fn == "join" and isinstance(node.func, ast.Attribute)
                         and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str))
            for kw in node.keywords:
                tuning_kw = bool(TUNING_CONTEXT.search(kw.arg or "")) or positional_cap_call
                if kw.arg and (NAME.search(kw.arg) or (kw.arg == "default" and fn == "add_argument") or positional_cap_call):
                    if _number(kw.value, include_zero=True):
                        hit(node, kw.arg, kw.value)
                    elif isinstance(kw.value, ast.Call) and tuning_kw:
                        for value in number_parts(
                            kw.value, include_zero=True, coerced_strings=True,
                            use_node=node if tuning_kw and numeric_alias_expression(kw.value) else None,
                        ):
                            hit(node, kw.arg, value)
                    else:
                        for value in fallback_parts(
                            kw.value, include_zero=True, scan_get_defaults=tuning_kw,
                            scan_arithmetic_factors=tuning_kw,
                            use_node=node if tuning_kw and numeric_alias_expression(kw.value) else None,
                        ):
                            hit(node, kw.arg, value)
            if fn in CALLS and node.args:
                if _number(node.args[0]):
                    hit(node, fn, node.args[0])
                elif not text_join:
                    for value in number_parts(
                        node.args[0], coerced_strings=True,
                        use_node=node if numeric_alias_expression(node.args[0]) else None,
                    ):
                        hit(node, fn, value)
                for index, parameter in enumerate(positional_parameters(node.func)[1:len(node.args)], start=1):
                    if TUNING_CONTEXT.search(parameter):
                        for value in number_parts(
                            node.args[index], include_zero=True, coerced_strings=True,
                            use_node=node if numeric_alias_expression(node.args[index]) else None,
                        ):
                            hit(node, parameter, value)
            elif POSITIONAL_TIME_CALL.search(fn) or positional_cap_call:
                for arg in node.args:
                    for value in number_parts(
                        arg, include_zero=True, coerced_strings=True,
                        use_node=node if numeric_alias_expression(arg) else None,
                    ):
                        hit(node, fn, value)
            elif fn not in CALLS:
                for index, parameter in enumerate(positional_parameters(node.func)[:len(node.args)]):
                    if TUNING_CONTEXT.search(parameter):
                        for value in number_parts(
                            node.args[index], include_zero=True, coerced_strings=True,
                            use_node=node if numeric_alias_expression(node.args[index]) else None,
                        ):
                            hit(node, parameter, value)
            if fn == "range" and node.args:
                values = ([node.args[-1]] if _number(node.args[-1], include_zero=True)
                          else fallback_parts(
                              node.args[-1], include_zero=True, scan_get_defaults=True,
                              use_node=node if numeric_alias_expression(node.args[-1]) else None,
                          ))
                for value in values:
                    if ast.unparse(value) not in ("1", "2"):
                        hit(node, "range", value)
            if fn in ("min", "max"):
                for arg in node.args:
                    values = [arg] if _number(arg) else fallback_parts(arg, scan_get_defaults=True)
                    for value in values:
                        if ast.unparse(value) not in ("1", "2", "3"):
                            hit(node, fn, value)
        elif isinstance(node, ast.Compare):
            if re.search(r"time|age|elapsed|since|tries|attempt|retr|count|deadline|monotonic|streak|rounds", ast.unparse(node), re.IGNORECASE):
                for side in [node.left, *node.comparators]:
                    values = [side] if _number(side) else fallback_parts(side, scan_get_defaults=True)
                    for value in values:
                        if ast.unparse(value) not in ("1", "2"):
                            hit(node, "compare", value)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                key = target.slice if isinstance(target, ast.Subscript) else None
                name = (key.value if isinstance(key, ast.Constant) and isinstance(key.value, str)
                        else getattr(target, "id", getattr(target, "attr", "")))
                mapping_key = isinstance(target, ast.Subscript) and isinstance(key, ast.Constant) and isinstance(key.value, str)
                setting_context = bool(TUNING_CONTEXT.search(name) or mapping_key)
                if (MAPPING_CONTEXT.search(name) if mapping_key else NAME.search(name)):
                    if _number(node.value, include_zero=True):
                        hit(node, name, node.value)
                    elif (setting_context and isinstance(node.value, ast.Call)
                          and (node.value.func.attr if isinstance(node.value.func, ast.Attribute)
                               else getattr(node.value.func, "id", "")) not in {"get", "max", "min", "range"}):
                        for value in number_parts(node.value, include_zero=True):
                            hit(node, f"{name} addend", value)
                    else:
                        for addend in addends(
                            node.value, include_zero=True, scan_get_defaults=setting_context,
                            scan_arithmetic_factors=setting_context,
                        ):
                            hit(node, f"{name} addend", addend)
        elif isinstance(node, ast.AugAssign):
            name = getattr(node.target, "id", getattr(node.target, "attr", ""))
            if NAME.search(name):
                if _number(node.value, include_zero=True):
                    hit(node, name, node.value)
                else:
                    for value in fallback_parts(
                        node.value, include_zero=True, scan_get_defaults=bool(TUNING_CONTEXT.search(name)),
                        scan_arithmetic_factors=bool(TUNING_CONTEXT.search(name)),
                    ):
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
                        for value in fallback_parts(
                            default, include_zero=True, scan_get_defaults=bool(TUNING_CONTEXT.search(arg.arg)),
                            scan_arithmetic_factors=bool(TUNING_CONTEXT.search(arg.arg)),
                        ):
                            hit(node, f"{node.name}({arg.arg})", value)
            if RETURN_NAME.search(node.name) or node.name in RETURN_NAMES:
                for child in ast.walk(node):
                    if isinstance(child, ast.Return) and child.value is not None:
                        if _number(child.value, include_zero=True):
                            hit(child, f"{node.name} return", child.value)
                        else:
                            for addend in addends(
                                child.value, include_zero=True, scan_get_defaults=bool(TUNING_CONTEXT.search(node.name)),
                                scan_arithmetic_factors=bool(TUNING_CONTEXT.search(node.name)),
                            ):
                                hit(child, f"{node.name} addend", addend)
    if scan_embedded:
        for node in ast.walk(tree):
            if (not isinstance(node, ast.Constant) or not isinstance(node.value, str)
                    or not re.search(r"\d", node.value)
                    or not (NAME.search(node.value) or MAPPING_CONTEXT.search(node.value)
                            or POSITIONAL_CAP_CALL.search(node.value)
                            or re.search(r"\b(?:range|min|max)\s*\(", node.value))):
                continue
            try:
                embedded = scan(node.value, scan_embedded=False)
            except SyntaxError:
                continue
            for _, entry in embedded:
                result = (node.lineno, entry)
                if include_context:
                    result += (site_context(node),)
                found.append(result)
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
fixed("chain/config.py", "the existing [updates] interval has its own setting", "hours addend=6")
fixed("chain/config.py", SENTINEL, "compare=-1")
fixed("chain/container_egress.py", STOP, "timeout=2")
fixed("chain/container_egress.py", POLL, "sleep=0.1")
fixed("chain/controlled_agent.py", POLL, "run(interval)=0.1", "run_registered(interval)=0.1")
fixed("chain/dependencies.py", FORMAT, "_MAX_VERSION_COMPONENT_DIGITS=4300", "maxsplit=1")
fixed("chain/dependencies.py", "how many package names a message shows", "compare=3")
fixed("chain/egress_proxy.py", PROXY, "TLS_RECORD_LIMIT=16384", "CLIENT_HELLO_TIMEOUT=10", "default=3128",
      "compare=1000", "limit=1000", "settimeout=10", "settimeout=30", "timeout=60", "blocked_log_count=1001")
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
fixed("chain/shared_authority.py", "existing workflow heartbeat and ownership-verification settings",
      "heartbeat_interval addend=900", "verify_delay_seconds=10")
fixed("chain/shared_authority.py", CAS, "range=3")
fixed("chain/shared_batch.py", CAS, "range=8")
fixed("chain/shared_capacity.py", CAS, "range=12")
fixed("chain/shared_checkpoint.py", STORED, "DEFAULT_MAX_FILE_BYTES=8 * 1024 * 1024", "DEFAULT_MAX_TOTAL_BYTES=64 * 1024 * 1024",
      "__init__(heartbeat_interval)=15 * 60", "__init__(checkpoint_interval)=15 * 60")
fixed("chain/shared_checkpoint.py", POLL, "__init__(poll_interval)=0.25")
fixed("chain/shared_checkpoint.py", CAS, "range=3")
fixed("chain/shared_checkpoint.py", FORMAT, "maxsplit=1")
fixed("chain/shared_config.py", FORMAT, "range=4")
fixed("chain/shared_config.py", RULE, "file_limit addend=8388608", "total_limit addend=67108864")
fixed("chain/shared_config.py", STORED, "interval addend=6 * 3600")
fixed("chain/shared_environments.py", CAS, "range=12")
fixed("chain/shared_steps.py", ALL_PAGES, "max_pages=1000")
fixed("chain/shared_steps.py", FORMAT, "range=4")
fixed("chain/shared_steps.py", STORED, "heartbeat_interval addend=900", "checkpoint_interval addend=900",
      "workflow_cap addend=5", "interval addend=6 * 3600")
fixed("chain/shared_steps.py", "the first retry count is zero", "tries addend=0")
fixed("chain/shared_worker.py", STORED, "_private_git_copy(max_file_bytes)=8 * 1024 * 1024",
      "_private_git_copy(max_total_bytes)=64 * 1024 * 1024", "isolated_command(max_file_bytes)=8 * 1024 * 1024",
      "isolated_command(max_total_bytes)=64 * 1024 * 1024", "__init__(max_file_bytes)=8 * 1024 * 1024",
      "__init__(max_total_bytes)=64 * 1024 * 1024")
fixed("chain/shared_worker.py", STOP, "timeout=3")
fixed("chain/shared_worker.py", POLL, "max=0.1", "timeout=0.1")
fixed("chain/spend_simulate.py", RULE, "MIN_SAMPLES=3", "compare=20")
fixed("chain/ui_shoot.py", "blank screenshot rule; the script runs alone under uv", "compare=5")
fixed("chain/runners.py", "zero is the lower bound for a computed timer delay", "_timer addend=0.0", "Timer=0.0")
fixed("bin/pr-chain", SENTINEL, "agent_timeout=-1")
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
fixed("bin/pr-chain", "the first reconsideration and batch-land retry counts are zero",
      "retries addend=0", "tries addend=0")
fixed("bin/pr-chain", STORED, "delay addend=10", "heartbeat_interval=900")
fixed("bin/pr-chain-loop", TICK, "sleep=5", "sleep=2", "nap=5", "min=60")
fixed("bin/pr-chain-loop", THREADS, "min=8", "range=9")
fixed("bin/pr-chain-board", POLL, "sleep=0.8", "sleep=0.25")
fixed("bin/pr-chain-board", PAGES, "max_pages=10")
fixed("chain/chain_steps.py", "increments one redesign attempt", "tries addend=1")
fixed("chain/chain_steps.py", "-1 is the reverse scan's exclusive lower index", "range=-1")
fixed("chain/egress_proxy.py", "initializes or increments the blocked-message counter",
      "blocked_log_count=0", "blocked_log_count=1")
fixed("chain/github.py", "force a fresh read or reset the hourly counters", "max_age=0", "limited=0")
fixed("chain/github.py", "initializes or clears the secondary-rate-limit strike counter", "strikes=0")
fixed("chain/merge_flow.py", "a stalled Git transfer is aborted after the fixed low-speed safety window",
      "GIT_HTTP_LOW_SPEED_LIMIT='1000'")
fixed("chain/merge_flow.py", "rounds the displayed merge estimate to one decimal place", "minutes_to_land=1")
fixed("bin/pr-chain", "cooldown initially defaults to zero until its value is computed", "cooldown_seconds=0")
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
fixed("chain/github.py", "HTTP status codes and an event counter", "_limit_answer addend=(403, 429)", "_limit_answer addend='0'", "strikes addend=1")
fixed("chain/shared_capacity.py", SENTINEL, "max_focus addend=-1", "max_open_prs addend=-1")
fixed("chain/shared_steps.py", STORED, "max_hours addend=8", "delay_seconds=10")
fixed("chain/shared_steps.py", "lifecycle claim IDs use milliseconds", "stage addend=1000")
fixed("chain/shared_worker.py", POLL, "deadline addend=0.1")
fixed("chain/chain_engine.py", SENTINEL, "limit_of addend='inf'", "limits addend='inf'")
fixed("chain/place_log.py", SENTINEL, "limit addend='inf'", "limit='inf'", "limit=-1")
fixed("chain/shared_steps.py", SENTINEL, "limit addend='inf'", "limit_focus addend='inf'", "limit_open addend='inf'")
fixed("chain/shared_worker.py", "None means the worker has no timeout", "deadline addend='inf'")
fixed("chain/shared_worker.py", "bounds emergency Docker cleanup calls so worker reaping cannot hang",
      "_WORKER_DOCKER_CLEANUP_TIMEOUT=8")
fixed("chain/shared_worker.py", "bounds Docker inspect argument batches", "range=128")
fixed("bin/pr-chain", "zero means the model command is not paused", "model_limit_until addend=0")
fixed("bin/pr-chain-board", SENTINEL, "cap='inf'")
fixed("bin/worktree-janitor", "the existing environment override for its minimum idle age", "MIN_IDLE_H addend='6'")
fixed("bin/pr-chain", SENTINEL, "AGENT_TIMEOUT addend=-1", "agent_tokens addend=-1")
fixed("bin/pr-chain", "the Python suite gets three check-timeout allowances; other checks get one",
      "fold_timeout addend=3", "fold_timeout addend=1")
fixed("bin/pr-chain", STORED, "max_issues addend=5")
fixed("bin/pr-chain", "priority labels use their final digit and 9 means no priority", "min=-1", "min=[9]", "min=9")
fixed("bin/pr-chain", "a large finite loop bound represents the configured no-limit drift sentinel", "range=10 ** 9")
fixed("bin/pr-chain", "a thread pool needs one worker when the candidate list is empty", "max_workers=1")
fixed("bin/pr-chain-board", "Codex usage reads capture group one", "codex_usage addend=1")
fixed("bin/pr-chain-board", "the result summary previews at most 80 characters", "first addend=80")
fixed("bin/pr-chain-board", "zero is the empty value for a day's spend totals", "days=0.0", "days=0")
fixed("bin/pr-chain-board", "closed pull requests keep the newest 100 rows to bound detail reads (#353)",
      "max_pages=1", "limit=100")
fixed("bin/pr-chain-board", "cache age cannot be negative", "merges_age=0")
fixed("bin/pr-chain-board", "fallback for the existing [updates] interval setting", "interval addend=6 * 3600")
fixed("bin/pr-chain-loop", "the configured backoff doubles until its maximum", "backoff_secs addend=2")
fixed("bin/pr-chain-loop", "range endpoint includes the configured number of resume slots", "RESUME_SLOTS addend=1")
fixed("chain/chain_steps.py", "the redesign attempt counter starts at zero before it increments", "tries addend=0")
fixed("chain/config.py", "zero is valid for the existing update drain setting", "updates_drain_resume_minutes addend=0")
fixed("chain/github.py", "a rate-limit strike counter starts at zero", "strikes addend=0")
fixed("chain/shared_authority.py", "a counter of timed-out pushes starts at zero", "timeouts=0")
fixed("chain/report.py", "an elapsed-seconds accumulator starts at zero", "secs addend=0")
fixed("chain/shared_config.py", "zero is a valid existing update interval", "valid_interval addend=0")
fixed("chain/shared_steps.py", "zero means the workflow opens no issues, or initializes a retry counter",
      "max_issues addend=0", "retry_cap_hit addend=0")
fixed("chain/shared_steps.py", "rounds saved retry timestamps up to whole seconds", "build_error_retry_at addend=0",
      "build_error_retry_at addend=0.999", "build_error_retry_at addend=1")
fixed("chain/shared_steps.py", "one-based index of the model-name regex capture group", "limit_model addend=1")
fixed("chain/shared_steps.py", "increments the per-head retry counter once", "_retryable_state_fields addend=1", "retries=1")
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
fixed("bin/pr-chain-board", "caps an error excerpt at 160 characters", "reset_retries addend=160")
fixed("bin/pr-chain-loop", "zero is the initial retry backoff and waited-time value", "backoff_secs addend=0", "waited addend=0")
fixed("chain/config.py", "converts the existing update interval from hours to seconds",
      "updates_check_interval_seconds addend=3600")
fixed("chain/github.py", "increments the GitHub limited-event counter once", "limited=1")
fixed("chain/merge_flow.py", "advances to the next merge-flow root", "waiting addend=1")
fixed("chain/shared_publisher.py", "converts the configured retry window from hours to milliseconds",
      "timeline_retry_after_ms addend=3600000")
fixed("chain/spend_simulate.py", "indexes the lower and upper seconds estimates", "secs addend=0", "secs addend=1")
fixed("bin/pr-chain", "clamps the calculated fold timeout at zero", "fold_timeout addend=0")
fixed("bin/pr-chain", "rounds calculated retry seconds up and converts the legacy window to seconds",
      "cooldown_seconds addend=0.999", "window_hours addend=3600")
fixed("bin/pr-chain", "converts the configured CI wait from minutes to seconds", "limit addend=60")
fixed("bin/pr-chain-board", "converts the existing update interval from seconds to hours",
      "_updates_interval_hours addend=3600")
fixed("bin/pr-chain-board", "converts hours to seconds for activity-chart buckets", "hours addend=3600")
fixed("bin/worktree-janitor", "converts an idle duration from seconds to hours", "idle_hours addend=3600")

# (file, expression): exact safe statement context and occurrence count.
FIXED_CONTEXTS = {
    ('bin/pr-chain', 'AGENT_TIMEOUT addend=-1'): {'<module>|df3767b9293f|340:0': 1},
    ('bin/pr-chain', 'CAPS addend=0'): {'<module>|a95c98be9d57|338:0': 1},
    ('bin/pr-chain', 'agent_run_count return=0'): {'agent_run_count|b2bbc444950f|897:8': 1},
    ('bin/pr-chain', 'agent_timeout=-1'): {'<module>|df3767b9293f|340:0': 1},
    ('bin/pr-chain', 'agent_tokens addend=-1'): {'agent_tokens|32f8e48bfb36|3061:8': 1},
    ('bin/pr-chain', 'caps addend=0'): {'review|ea1ffe1bcdae|4140:4': 1},
    ('bin/pr-chain', 'compare=-1'): {'main|caa41d47696f|8871:8': 1},
    ('bin/pr-chain', 'compare=100'): {'batch_runner_diagnosis|dabc8671c4bb|7843:8': 1, 'lost_runner_ci_failures|dabc8671c4bb|4582:16': 1},
    ('bin/pr-chain', 'controller_wait_timeout addend=0'): {'_run_shared_agent|71698c92ae51|2829:16': 1},
    ('bin/pr-chain', 'cooldown_seconds addend=0.999'): {'issue_retry_policy|1bee2eb22139|5349:12': 1, 'issue_retry_policy|acc5e250811e|5368:4': 1},
    ('bin/pr-chain', 'cooldown_seconds=0'): {'issue_retry_policy|f822474834bf|5336:4': 1},
    ('bin/pr-chain', 'deadline addend=1'): {'die|a2a6ab8afa6b|1262:8': 1},
    ('bin/pr-chain', 'deadline addend=2'): {'die|a2a6ab8afa6b|1262:8': 1},
    ('bin/pr-chain', 'deadline addend=3600'): {'die|a2a6ab8afa6b|1262:8': 1},
    ('bin/pr-chain', 'deadline addend=60'): {'wait_ci|2adf79a7d0fc|4914:4': 1},
    ('bin/pr-chain', 'default=1'): {'main|71ec6c31af66|8852:4': 1},
    ('bin/pr-chain', 'default=2'): {'main|4be3b53cdbc4|8853:4': 1},
    ('bin/pr-chain', 'default=5.0'): {'main|abf372e1b17b|8867:4': 1},
    ('bin/pr-chain', 'delay addend=10'): {'_shared_batch_activate|e24e087e94ce|7479:8': 1},
    ('bin/pr-chain', 'fold_timeout addend=0'): {'fold_timeout|5b80361033b5|3447:4': 1},
    ('bin/pr-chain', 'fold_timeout addend=1'): {'fold_timeout|5b80361033b5|3447:4': 1},
    ('bin/pr-chain', 'fold_timeout addend=3'): {'fold_timeout|5b80361033b5|3447:4': 1},
    ('bin/pr-chain', 'heartbeat_interval=900'): {'_shared_batch_activate|2e19d4c61eb6|7497:8': 1},
    ('bin/pr-chain', 'limit addend=60'): {'batch_retry_runner|dbc88e05b0db|8027:4': 1, 'batch_runner_retry_pending|dbc88e05b0db|7982:4': 1},
    ('bin/pr-chain', 'max=10'): {'_shared_batch_discover_open|7a4a9027035a|7311:4': 1, '_shared_batch_open_members|d9791cc804c2|7347:4': 1, 'open_issues|8a2e68c85ce1|1614:4': 1},
    ('bin/pr-chain', 'max=30'): {'scout|c0f4e4dc279d|6109:8': 1, 'write_open_issues|d29617f162f1|3647:8': 1},
    ('bin/pr-chain', 'max_age=0'): {'_shared_batch_discover_open|7a4a9027035a|7311:4': 1, '_shared_batch_open_members|d9791cc804c2|7347:4': 1, 'ci_evidence|31c96998903f|3955:8': 1, 'pr_info|9137fb46e88a|3114:4': 1, 'shared_existing_issue_pr|e8b7172fdaf7|5937:4': 1},
    ('bin/pr-chain', 'max_issues addend=0'): {'scout|26b4dd2e3af5|6096:4': 1},
    ('bin/pr-chain', 'max_issues addend=5'): {'scout|26b4dd2e3af5|6096:4': 1},
    ('bin/pr-chain', 'max_pages=1000'): {'shared_existing_issue_pr|e8b7172fdaf7|5937:4': 1},
    ('bin/pr-chain', 'max_workers=1'): {'shared_resume_all|a90cfd937686|7214:4': 1},
    ('bin/pr-chain', 'maxsplit=2'): {'finding_key|a8956e6ee660|3623:8': 1},
    ('bin/pr-chain', 'min=-1'): {'label_prio|d92a77cc0e65|1647:4': 1},
    ('bin/pr-chain', 'min=8'): {'resume_worker_limit|f2c8f9fcd95c|6884:8': 1},
    ('bin/pr-chain', 'min=9'): {'rank|4310542600c2|1666:8': 1},
    ('bin/pr-chain', 'min=[9]'): {'label_prio|d92a77cc0e65|1647:4': 1},
    ('bin/pr-chain', 'model_limit_until addend=0'): {'model_limit_until|5a1e02fafc1b|2099:4': 1},
    ('bin/pr-chain', 'page=1'): {'batch_runner_diagnosis|8d6a6cbac1d7|7845:8': 1, 'lost_runner_ci_failures|8867d7eede58|4615:12': 1, 'lost_runner_ci_failures|8d6a6cbac1d7|4584:16': 1, 'lost_runner_ci_failures|8d6a6cbac1d7|4632:16': 1},
    ('bin/pr-chain', 'range=10 ** 9'): {'audit_current|2f476e10e943|5033:4': 1},
    ('bin/pr-chain', 'range=8'): {'acquire_resume_worker_slot|e69c38767dba|6901:16': 1},
    ('bin/pr-chain', 'resume_worker_limit return=1'): {'resume_worker_limit|4d9e3bd49f1c|6886:8': 1},
    ('bin/pr-chain', 'retries addend=0'): {'build_issue|98c071b76815|5720:4': 1},
    ('bin/pr-chain', 'retries=1'): {'build_issue|8ce0176b6c75|5727:8': 1, 'doctor|60352d76cff6|6803:16': 1},
    ('bin/pr-chain', 'retries_left addend=0'): {'issue_retry_policy|1c1042b00cb7|5335:4': 2},
    ('bin/pr-chain', 'review_wait addend=0'): {'later_owned|4cd811b552aa|4851:4': 1},
    ('bin/pr-chain', 'secs=0'): {'_run_agent|6cf2ca5f9a13|2995:8': 1, '_run_agent|f7bc62c71c7a|2984:12': 1, '_shared_agent_failure|e96bfcbd9182|2611:4': 1},
    ('bin/pr-chain', 'sleep=0.1'): {'acquire_resume_worker_slot|e59886e6c0c8|6920:8': 1},
    ('bin/pr-chain', 'sleep=1'): {'stop_procs_in|347189d1cdc9|3225:12': 1},
    ('bin/pr-chain', 'timeout=2'): {'_run_shared_agent|dc480e31ffc1|2841:24': 1, '_spawn|931d29279526|426:12': 1, '_spawn|dc480e31ffc1|421:12': 1, '_spawn|dc480e31ffc1|431:12': 1},
    ('bin/pr-chain', 'tries addend=0'): {'batch_open_step|b37f00870527|8255:4': 1},
    ('bin/pr-chain', 'tries=1'): {'batch_open_step|48f5de7f4ce6|8264:8': 1},
    ('bin/pr-chain', 'window_hours addend=3600'): {'issue_retry_policy|d0cd828ae859|5366:8': 1},
    ('bin/pr-chain-board', '_updates_interval_hours addend=3600'): {'_updates_interval_hours|485a0cd403cb|2471:8': 1},
    ('bin/pr-chain-board', 'agents=0'): {'running_chains|61150bcf809e|394:4': 1},
    ('bin/pr-chain-board', 'agents=1'): {'running_chains|78977f91a266|397:12': 1},
    ('bin/pr-chain-board', "cap='inf'"): {'run_use|744069617c1d|2246:4': 1},
    ('bin/pr-chain-board', 'codex_usage addend=1'): {'codex_usage|142df8cd48eb|1021:8': 1},
    ('bin/pr-chain-board', 'compare=120'): {'_run_row|a22f47497981|2759:4': 1},
    ('bin/pr-chain-board', 'days=0'): {'spend_table|f56c45070b52|3067:4': 1},
    ('bin/pr-chain-board', 'days=0.0'): {'spend_table|f56c45070b52|3067:4': 1},
    ('bin/pr-chain-board', 'deadline addend=60'): {'log_epoch|6487b665c9be|842:4': 1},
    ('bin/pr-chain-board', 'first addend=0'): {'_run_row|80e27db7423b|2756:4': 1, 'note|65c5ea3afdb6|2078:4': 1},
    ('bin/pr-chain-board', 'first addend=80'): {'_run_row|80e27db7423b|2756:4': 1},
    ('bin/pr-chain-board', 'hours addend=3600'): {'activity_view|f19ff42344fe|3121:4': 1},
    ('bin/pr-chain-board', 'interval addend=6 * 3600'): {'_board_update_background_loop|4b2251e67db8|2591:12': 1},
    ('bin/pr-chain-board', 'limit=100'): {'pr_rows|672e7dfd4bfd|1919:4': 1},
    ('bin/pr-chain-board', 'max_pages=1'): {'pr_rows|672e7dfd4bfd|1919:4': 1},
    ('bin/pr-chain-board', 'max_pages=10'): {'issue_rows|17c961502e4a|2387:8': 1, 'pr_rows|672e7dfd4bfd|1919:4': 1},
    ('bin/pr-chain-board', 'merges_age=0'): {'activity_view|7253e28f1fbb|3178:4': 1},
    ('bin/pr-chain-board', 'min=23'): {'activity_view.bucket|d5aab5b7e875|3135:8': 1},
    ('bin/pr-chain-board', 'min=8'): {'read_threads|953f9a4d3ef2|418:8': 1},
    ('bin/pr-chain-board', 'min_interval=0'): {'handle_updates_post|195eb8e5649f|2644:8': 1},
    ('bin/pr-chain-board', 'range=24'): {'activity_view|f19ff42344fe|3121:4': 1},
    ('bin/pr-chain-board', 'reset_retries addend=160'): {'reset_retries|45c81c423d99|2305:16': 1},
    ('bin/pr-chain-board', 'retry_capped addend=0'): {'retry_capped|46be7118600c|2287:4': 1},
    ('bin/pr-chain-board', 'sleep=0.25'): {'_drain_watcher_worker|e3c4700b5d77|2554:12': 1},
    ('bin/pr-chain-board', 'sleep=0.8'): {'_trigger_board_restart|f26c1176b241|2509:4': 1},
    ('bin/pr-chain-board', 'sleep=5'): {'_board_update_background_loop|e580565cae3c|2571:8': 1},
    ('bin/pr-chain-board', 'stale_counts addend=0'): {'issue_pr_references|5ca4ec74cb5d|2345:8': 1},
    ('bin/pr-chain-board', 'timeout=3'): {'_source_revision|201fd55d3cad|2490:8': 1, '_source_revision|f7a825c32fba|2486:8': 1},
    ('bin/pr-chain-board', 'wait=0'): {'checks|d970901d2ce4|1846:4': 1},
    ('bin/pr-chain-loop', 'RESUME_SLOTS addend=1'): {'<module>|e02447fd4325|270:0': 3},
    ('bin/pr-chain-loop', 'backoff_secs addend=0'): {'backoff_secs|80a595895323|254:4': 1},
    ('bin/pr-chain-loop', 'backoff_secs addend=2'): {'backoff_secs|80a595895323|254:4': 3},
    ('bin/pr-chain-loop', 'min=60'): {'main|b186d6a8ef76|471:16': 1},
    ('bin/pr-chain-loop', 'min=8'): {'threads|549f218eebc6|81:8': 1},
    ('bin/pr-chain-loop', 'nap=5'): {'main|f8054f4944fa|499:16': 1},
    ('bin/pr-chain-loop', 'nap=60'): {'main|b186d6a8ef76|471:16': 1},
    ('bin/pr-chain-loop', 'range=9'): {'auto_slot|1fb120292829|235:4': 1},
    ('bin/pr-chain-loop', 'sleep=2'): {'main|4912bd1c223a|524:16': 1},
    ('bin/pr-chain-loop', 'sleep=5'): {'nap|e580565cae3c|342:8': 1},
    ('bin/pr-chain-loop', 'waited addend=0'): {'main|83f40f3d87ab|479:12': 1},
    ('bin/worktree-janitor', "MIN_IDLE_H addend='6'"): {'<module>|d73e38d2e9eb|45:0': 1},
    ('bin/worktree-janitor', 'idle_hours addend=3600'): {'idle_hours|ee953ffb70ec|111:4': 1},
    ('chain/agent_mailbox.py', 'compare=4000'): {'AgentMailbox.submit|c9083b0dd2ff|54:8': 1},
    ('chain/agent_scope.py', 'sleep=0.05'): {'AgentScope.start|ae7f0bbbae53|105:12': 1},
    ('chain/chain_engine.py', "limit_of addend='inf'"): {'limit_of|8ac5513d9f1e|46:8': 1},
    ('chain/chain_engine.py', 'limit_of addend=-1'): {'limit_of|8ac5513d9f1e|46:8': 1},
    ('chain/chain_engine.py', "limits addend='inf'"): {'run|f73fdfc8bad7|240:4': 1},
    ('chain/chain_engine.py', 'limits addend=-1'): {'run|f73fdfc8bad7|240:4': 1},
    ('chain/chain_steps.py', 'range=-1'): {'failed_in_a_row|437cd4d65df2|182:4': 1},
    ('chain/chain_steps.py', 'tries addend=0'): {'agent_redesign|4ff04f481188|223:4': 1},
    ('chain/chain_steps.py', 'tries addend=1'): {'agent_redesign|4ff04f481188|223:4': 1},
    ('chain/config.py', 'agent_timeout addend=-1'): {'agent_timeout|0a6f977bb086|817:8': 1, 'agent_timeout|66514feaf1fa|819:4': 1},
    ('chain/config.py', 'agent_timeout addend=60'): {'agent_timeout|66514feaf1fa|819:4': 1},
    ('chain/config.py', 'compare=-1'): {'agent_timeout|66514feaf1fa|819:4': 1},
    ('chain/config.py', 'hours addend=6'): {'updates_check_interval_seconds|9effa4bac67b|762:8': 1},
    ('chain/config.py', 'max=60'): {'updates_check_interval_seconds|9182a2e5557a|764:12': 1},
    ('chain/config.py', 'raw_interval addend=6'): {'Cfg.load|b160e902db1f|507:8': 2},
    ('chain/config.py', 'raw_minutes addend=20'): {'Cfg.load|66e236d2eebb|512:8': 2},
    ('chain/config.py', 'updates_check_interval_hours=6'): {'Cfg.load|5332592f9eea|511:12': 1},
    ('chain/config.py', 'updates_check_interval_seconds addend=3600'): {'updates_check_interval_seconds|9182a2e5557a|764:12': 1},
    ('chain/config.py', 'updates_drain_resume_minutes addend=0'): {'Cfg.load|495ecf9bff6c|513:8': 1},
    ('chain/config.py', 'updates_drain_resume_minutes addend=1440'): {'Cfg.load|495ecf9bff6c|513:8': 1},
    ('chain/config.py', 'updates_drain_resume_minutes addend=20'): {'Cfg.load|495ecf9bff6c|513:8': 1},
    ('chain/container_egress.py', 'sleep=0.1'): {'DockerEgressNetwork._wait_ready|e59886e6c0c8|96:16': 1},
    ('chain/container_egress.py', 'timeout=2'): {'DockerEgressNetwork._wait_ready|9d9fc3d89fb7|93:16': 1},
    ('chain/controlled_agent.py', 'run(interval)=0.1'): {'run|dc2d3df2ab24|18:0': 1},
    ('chain/controlled_agent.py', 'run_registered(interval)=0.1'): {'run_registered|13953a49a7c1|85:0': 1},
    ('chain/dependencies.py', '_MAX_VERSION_COMPONENT_DIGITS=4300'): {'<module>|a561f86e6231|30:0': 1},
    ('chain/dependencies.py', 'compare=3'): {'_package_summary|f95957e1e493|145:4': 1},
    ('chain/dependencies.py', 'maxsplit=1'): {'metadata_only_findings|4633bcedfee4|271:8': 1},
    ('chain/egress_proxy.py', 'CLIENT_HELLO_TIMEOUT=10'): {'<module>|a2e1ad52b341|84:0': 1},
    ('chain/egress_proxy.py', 'TLS_RECORD_LIMIT=16384'): {'<module>|9da62408ba46|83:0': 1},
    ('chain/egress_proxy.py', 'blocked_log_count=0'): {'EgressProxyServer.__init__|da821c6c9036|186:8': 1},
    ('chain/egress_proxy.py', 'blocked_log_count=1'): {'EgressProxyServer.log_blocked|05995b65d83e|199:12': 1},
    ('chain/egress_proxy.py', 'blocked_log_count=1001'): {'EgressProxyServer.log_blocked|581e8af0f856|195:20': 1},
    ('chain/egress_proxy.py', 'compare=1000'): {'EgressProxyServer.log_blocked|750871237f52|191:12': 1, 'EgressProxyServer.log_blocked|ae418d038d64|192:16': 1},
    ('chain/egress_proxy.py', 'default=3128'): {'main|2734aa7eb288|312:4': 1},
    ('chain/egress_proxy.py', 'limit=1000'): {'EgressProxyServer.log_blocked|7aeb21fb26d8|193:20': 1},
    ('chain/egress_proxy.py', 'settimeout=10'): {'EgressProxyHandler.do_CONNECT|842c08b2fe04|236:12': 1},
    ('chain/egress_proxy.py', 'settimeout=30'): {'EgressProxyHandler.do_CONNECT|1bcdf1168a2d|265:12': 1, 'EgressProxyHandler.do_CONNECT|cb302f3692bc|266:12': 1},
    ('chain/egress_proxy.py', 'timeout=60'): {'EgressProxyHandler._tunnel|16249474cc58|278:16': 1},
    ('chain/github.py', 'EX_LIMITED=75'): {'<module>|1116e4558786|31:0': 1},
    ('chain/github.py', "_limit_answer addend='0'"): {'_limit_answer|af4f587ac2bf|375:4': 1},
    ('chain/github.py', '_limit_answer addend=(403, 429)'): {'_limit_answer|af4f587ac2bf|375:4': 1},
    ('chain/github.py', 'compare=1000'): {'Client.issue_dependency_counts|2066b16d9847|751:8': 1},
    ('chain/github.py', 'issue_dependency_counts(max_pages)=1000'): {'Client.issue_dependency_counts|44f196e3c92a|749:4': 1},
    ('chain/github.py', 'issues(max_pages)=10'): {'Client.issues|8773e26efca7|717:4': 1},
    ('chain/github.py', 'limited=0'): {'Guard._update|15ef64dba5d1|241:16': 1, 'Guard.trip.f|6aef76596b2a|290:12': 1},
    ('chain/github.py', 'limited=1'): {'Guard.trip.f|6aef76596b2a|290:12': 1},
    ('chain/github.py', 'max_age=0'): {'Client.files|daa971a206db|647:8': 1, 'Client.get_forever|abd1207a2d72|580:8': 1, 'Client.prs|556cbd47488a|666:8': 1},
    ('chain/github.py', 'max_pages=30'): {'Client.files|daa971a206db|647:8': 1},
    ('chain/github.py', 'prs(max_pages)=10'): {'Client.prs|89d338c29872|659:4': 1},
    ('chain/github.py', 'strikes addend=0'): {'Guard.trip.f|c36226d283ac|287:12': 2},
    ('chain/github.py', 'strikes addend=1'): {'Guard.trip.f|c36226d283ac|287:12': 1},
    ('chain/github.py', 'strikes=0'): {'Guard._read|d5a9b917a502|222:12': 1, 'Guard.observe.f|49525eb42ca1|273:16': 1},
    ('chain/merge_flow.py', "GIT_HTTP_LOW_SPEED_LIMIT='1000'"): {'<module>|6a2242dc80f6|39:0': 1},
    ('chain/merge_flow.py', 'land_window return=0'): {'land_window|b2bbc444950f|443:8': 1},
    ('chain/merge_flow.py', 'land_window return=1'): {'land_window|4d9e3bd49f1c|394:8': 1, 'land_window|4d9e3bd49f1c|428:8': 1, 'land_window|4d9e3bd49f1c|448:4': 1},
    ('chain/merge_flow.py', 'land_window return=2'): {'land_window|7ed7e807c39d|446:8': 1},
    ('chain/merge_flow.py', 'max=10'): {'_gh_open_prs|c5ef0fdae30e|482:4': 1},
    ('chain/merge_flow.py', 'max_pages=10'): {'_gh_open_prs|ed528ad40441|488:12': 1},
    ('chain/merge_flow.py', 'minutes_to_land=1'): {'plan|2c7a382c9da9|190:4': 1},
    ('chain/merge_flow.py', 'waiting addend=1'): {'plan|585368e0edb7|181:8': 1},
    ('chain/place_log.py', "limit addend='inf'"): {'_state_from_log|b111cef22ea2|156:20': 1, '_state_from_log|b111cef22ea2|170:16': 1},
    ('chain/place_log.py', "limit='inf'"): {'_write|6077bd76368f|243:4': 1},
    ('chain/place_log.py', 'limit=-1'): {'_write|6077bd76368f|243:4': 1},
    ('chain/procs.py', 'timeout=2'): {'pid_alive|f645f3c34721|71:8': 1},
    ('chain/recovery.py', 'maxsplit=1'): {'process_start|c943693cf35b|42:12': 1},
    ('chain/recovery.py', 'min=0.1'): {'acquire_stage_lock|4a6e03b78b9a|74:12': 1},
    ('chain/recovery.py', 'sleep=0.1'): {'acquire_stage_lock|4a6e03b78b9a|74:12': 1, 'wait_for_agent|e59886e6c0c8|228:8': 1},
    ('chain/report.py', 'agent_secs=0.0'): {'build|c37f3eec0a71|175:8': 1},
    ('chain/report.py', 'secs addend=0'): {'build|4a2a294d9803|182:20': 1},
    ('chain/runners.py', 'Timer=0.0'): {'ManagedCloudRunner._schedule_cleanup|c465630bf2e2|456:8': 1},
    ('chain/runners.py', '__init__(per_host_limit)=1'): {'SSHRunner.__init__|fc2ae258b62d|244:4': 1},
    ('chain/runners.py', '_timer addend=0.0'): {'ManagedCloudRunner._schedule_cleanup|c465630bf2e2|456:8': 1},
    ('chain/screenshot_quality.py', 'compare=5'): {'screenshot_problems|5309b4b7c0d9|176:8': 1},
    ('chain/screenshot_quality.py', 'screenshot_color_count(limit)=5'): {'screenshot_color_count|f6e1a22fe216|27:0': 1},
    ('chain/shared_authority.py', 'GITHUB_RESET_SECONDS=3600'): {'<module>|da98aa89bbe0|49:0': 1},
    ('chain/shared_authority.py', 'GIT_TIMEOUT_RC=124'): {'<module>|ceb35ee7046e|50:0': 1},
    ('chain/shared_authority.py', '__init__(heartbeat_interval_seconds)=900.0'): {'SharedAuthority.__init__|8f04ab96ecfb|820:4': 1},
    ('chain/shared_authority.py', '__init__(max_state_retries)=8'): {'SharedAuthority.__init__|8f04ab96ecfb|820:4': 1},
    ('chain/shared_authority.py', '__init__(verify_delay_seconds)=10.0'): {'SharedAuthority.__init__|8f04ab96ecfb|820:4': 1},
    ('chain/shared_authority.py', 'heartbeat_interval addend=900'): {'SharedAuthority.from_config|3f5a732d2991|991:8': 1},
    ('chain/shared_authority.py', 'range=3'): {'SharedAuthority.observe_staleness|b14d041db9d8|1258:8': 1},
    ('chain/shared_authority.py', 'timeouts=0'): {'GitPushRefStore.compare_and_swap|2e5406a65e22|677:8': 1},
    ('chain/shared_authority.py', 'verify_delay_seconds=10'): {'SharedAuthority.from_config|e3c1fe193e32|998:8': 1},
    ('chain/shared_batch.py', 'range=8'): {'_BatchAuthority._begin_effect_locked|88cadf11f986|70:8': 1, '_BatchAuthority._finish_effect_locked|ec02d8372f45|139:8': 1, '_BatchAuthority._update_branch_locked|aaa0816e627c|171:8': 1, '_BatchAuthority.retry_pending_timeline_effect|aa2b23a04a66|101:12': 1},
    ('chain/shared_capacity.py', 'max_focus addend=-1'): {'reserve|b1fa38e7a1df|107:4': 1},
    ('chain/shared_capacity.py', 'max_open_prs addend=-1'): {'reserve|bee4378a138c|108:4': 1},
    ('chain/shared_capacity.py', 'range=12'): {'release_held_ci_wait|09da45b7113c|56:4': 1, 'reserve|50efec032586|113:4': 1},
    ('chain/shared_checkpoint.py', 'DEFAULT_MAX_FILE_BYTES=8 * 1024 * 1024'): {'<module>|f5b11c7619fc|37:0': 1},
    ('chain/shared_checkpoint.py', 'DEFAULT_MAX_TOTAL_BYTES=64 * 1024 * 1024'): {'<module>|a4e16b9be024|38:0': 1},
    ('chain/shared_checkpoint.py', '__init__(checkpoint_interval)=15 * 60'): {'WorkerSupervisor.__init__|359b3be30c42|1711:4': 1},
    ('chain/shared_checkpoint.py', '__init__(heartbeat_interval)=15 * 60'): {'WorkerSupervisor.__init__|359b3be30c42|1711:4': 1},
    ('chain/shared_checkpoint.py', '__init__(poll_interval)=0.25'): {'WorkerSupervisor.__init__|359b3be30c42|1711:4': 1},
    ('chain/shared_checkpoint.py', 'maxsplit=1'): {'_is_obvious_placeholder|bff5ca311e33|314:12': 1},
    ('chain/shared_checkpoint.py', 'range=3'): {'read_checkpoint_manifest_for_resource|40d27697e80a|1464:4': 1, 'restore_for_resource|fbb7a3d9e510|1339:4': 1},
    ('chain/shared_checkpoint.py', 'timeout=0'): {'WorkerSupervisor.checkpoint_now|a78802a4d486|1785:16': 1, 'WorkerSupervisor.checkpoint_now|a78802a4d486|1795:16': 1},
    ('chain/shared_config.py', 'file_limit addend=8388608'): {'load_manifest|813d83c200de|196:4': 1},
    ('chain/shared_config.py', 'interval addend=6 * 3600'): {'validate_workflow|04c50c33ffb5|630:8': 1},
    ('chain/shared_config.py', 'range=4'): {'validate_workflow|d58970f894a9|580:8': 1},
    ('chain/shared_config.py', 'total_limit addend=67108864'): {'load_manifest|0404c5f9436e|197:4': 1},
    ('chain/shared_config.py', 'valid_interval addend=0'): {'validate_workflow|e47ad67763bc|631:8': 1},
    ('chain/shared_environments.py', 'range=12'): {'_register|6136eb853dac|51:4': 1},
    ('chain/shared_publisher.py', 'timeline_retry_after_ms addend=3600000'): {'timeline_retry_after_ms|9984132d805d|38:4': 1},
    ('chain/shared_steps.py', '_retryable_state_fields addend=1'): {'_retryable_state_fields|698ec652c201|4432:4': 1},
    ('chain/shared_steps.py', 'build_error_retry_at addend=0'): {'shared_build|30e5b96211e2|3735:8': 1},
    ('chain/shared_steps.py', 'build_error_retry_at addend=0.999'): {'shared_build|30e5b96211e2|3735:8': 1},
    ('chain/shared_steps.py', 'build_error_retry_at addend=1'): {'shared_build|30e5b96211e2|3735:8': 1},
    ('chain/shared_steps.py', 'checkpoint_interval addend=900'): {'_start_supervisor|cdbe7e761fa4|648:4': 1},
    ('chain/shared_steps.py', 'deadline addend=1'): {'_resting_state_fields|40ca9c68cab6|4479:4': 1},
    ('chain/shared_steps.py', 'deadline addend=2'): {'_resting_state_fields|40ca9c68cab6|4479:4': 1},
    ('chain/shared_steps.py', 'deadline addend=3600'): {'_resting_state_fields|40ca9c68cab6|4479:4': 1},
    ('chain/shared_steps.py', 'delay_seconds=10'): {'shared_scout|0d3afde848a9|4127:8': 1},
    ('chain/shared_steps.py', 'heartbeat_interval addend=900'): {'_start_supervisor|4b3c4d43819b|644:4': 1},
    ('chain/shared_steps.py', 'interval addend=6 * 3600'): {'shared_scout|6885db6aed12|4111:16': 1},
    ('chain/shared_steps.py', "limit addend='inf'"): {'_open_pr_places_full|569b39764e72|2273:4': 1},
    ('chain/shared_steps.py', "limit_focus addend='inf'"): {'_verify|c4bf817f8ad1|1017:16': 1},
    ('chain/shared_steps.py', 'limit_model addend=1'): {'_machine_park_wakes|7322c029aca1|2470:12': 1},
    ('chain/shared_steps.py', "limit_open addend='inf'"): {'_verify|34bfe389e6b1|1018:16': 1},
    ('chain/shared_steps.py', 'max_age=0'): {'_has_repro|8b3c365fc874|2120:4': 1, '_native_dependency_counts|d98e14295f8d|1427:4': 1, '_open_issues|df638c22d985|1419:4': 1, '_open_prs|89b9c6ec104b|1413:4': 1, '_reconcile_dependency_readiness|ec648811e9ce|3406:8': 1},
    ('chain/shared_steps.py', 'max_hours addend=8'): {'_resting_state_fields|6e5d132c5d50|4476:4': 2},
    ('chain/shared_steps.py', 'max_issues addend=0'): {'shared_scout|54cadec02b08|4083:4': 1},
    ('chain/shared_steps.py', 'max_pages=1000'): {'_native_dependency_counts|d98e14295f8d|1427:4': 1, '_open_issues|df638c22d985|1419:4': 1, '_open_prs|89b9c6ec104b|1413:4': 1},
    ('chain/shared_steps.py', 'range=4'): {'_choose|88f4dec34629|2318:4': 1, '_eligible_issues|e56021dcb86e|1970:4': 1, '_handoff_retry_candidates|e56021dcb86e|2032:4': 1, 'preview_prs|88f4dec34629|2238:4': 1},
    ('chain/shared_steps.py', 'retries=1'): {'_retryable_state_fields|698ec652c201|4432:4': 1},
    ('chain/shared_steps.py', 'retry_cap_hit addend=0'): {'finish|9128f076404a|4533:8': 1},
    ('chain/shared_steps.py', 'stage addend=1000'): {'finish|0b1381d135e4|4658:12': 1},
    ('chain/shared_steps.py', 'timeout=0'): {'_final_parked_checkpoint|f90e7e25b134|811:16': 1},
    ('chain/shared_steps.py', 'tries addend=0'): {'_wake_satisfied|29fe5708a7b2|2791:12': 1},
    ('chain/shared_steps.py', 'workflow_cap addend=5'): {'shared_scout|a9a87030c9fe|4081:4': 1},
    ('chain/shared_worker.py', '_WORKER_DOCKER_CLEANUP_TIMEOUT=8'): {'<module>|46ea77f58c6e|61:0': 1},
    ('chain/shared_worker.py', '__init__(max_file_bytes)=8 * 1024 * 1024'): {'IsolatedCommand.__init__|e98cf47ecc71|1009:4': 1},
    ('chain/shared_worker.py', '__init__(max_total_bytes)=64 * 1024 * 1024'): {'IsolatedCommand.__init__|e98cf47ecc71|1009:4': 1},
    ('chain/shared_worker.py', '_private_git_copy(max_file_bytes)=8 * 1024 * 1024'): {'_private_git_copy|038a4a1a810e|649:0': 1},
    ('chain/shared_worker.py', '_private_git_copy(max_total_bytes)=64 * 1024 * 1024'): {'_private_git_copy|038a4a1a810e|649:0': 1},
    ('chain/shared_worker.py', "deadline addend='inf'"): {'_container_supervisor|84a08659f781|1892:4': 1},
    ('chain/shared_worker.py', 'deadline addend=0.1'): {'_container_supervisor|84a08659f781|1892:4': 2},
    ('chain/shared_worker.py', 'isolated_command(max_file_bytes)=8 * 1024 * 1024'): {'isolated_command|ea87e8b9b1fc|1455:0': 1},
    ('chain/shared_worker.py', 'isolated_command(max_total_bytes)=64 * 1024 * 1024'): {'isolated_command|ea87e8b9b1fc|1455:0': 1},
    ('chain/shared_worker.py', 'max=0.1'): {'_container_supervisor|84a08659f781|1892:4': 1},
    ('chain/shared_worker.py', 'range=128'): {'_worker_container_mounts|4649e42ab3c6|463:4': 1},
    ('chain/shared_worker.py', 'timeout=0.1'): {'_container_supervisor|649e63e34eac|1909:20': 1},
    ('chain/shared_worker.py', 'timeout=3'): {'ContainerWorkerProcess.stop|d204f9b492c3|1776:12': 1, '_stop_container_child|94596220db30|1839:12': 1, '_stop_container_child|94596220db30|1843:16': 1},
    ('chain/spend_simulate.py', 'MIN_SAMPLES=3'): {'<module>|a9481991a0e9|6:0': 1},
    ('chain/spend_simulate.py', 'compare=20'): {'estimate|ec3fa80370c0|66:4': 1},
    ('chain/spend_simulate.py', 'secs addend=0'): {'estimate|fa49a932ab53|92:8': 1},
    ('chain/spend_simulate.py', 'secs addend=1'): {'estimate|fa49a932ab53|92:8': 1},
    ('chain/ui_shoot.py', 'compare=5'): {'<module>|87a57073c416|101:20': 1},
}


class EveryNumberIsASetting(unittest.TestCase):
    def test_context_hash_is_stable_for_expression_contexts(self):
        self.assertEqual(
            scan("def wait_for_result(timeout=1):\n    return timeout\n", include_context=True),
            [(1, "wait_for_result(timeout)=1", "wait_for_result|07eb75a63da9|1:0")],
        )

    def test_context_hash_is_stable_for_empty_tuple_expressions(self):
        source = "def wait_for_result():\n    return wait_for_result((), timeout=1)\n"
        self.assertEqual(scan(source, include_context=True),
                         [(2, "timeout=1", "wait_for_result|7d4b1579db46|2:4")])

    def test_source_holds_no_hidden_number(self):
        found, used = [], Counter()
        expected = {
            (name, entry, context): count
            for (name, entry), contexts in FIXED_CONTEXTS.items()
            for context, count in contexts.items()
        }
        for pattern in SCANNED:
            for path in sorted(ROOT.glob(pattern)):
                if not path.is_file():
                    continue
                name = path.relative_to(ROOT).as_posix()
                for line, entry, context in scan(path.read_text(encoding="utf-8"), include_context=True):
                    site = (name, entry, context)
                    if site in expected and used[site] < expected[site]:
                        used[site] += 1
                    else:
                        found.append(f"{name}:{line}: {entry}")
        self.assertEqual(found, [], "hardcoded: add a setting to config.TUNING, or a reason to FIXED")
        self.assertEqual(set(FIXED_CONTEXTS), set(FIXED), "every FIXED reason needs exact source contexts")
        self.assertEqual(dict(used), expected, "FIXED source contexts that no longer match")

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

    def test_every_default_is_documented_in_the_template_and_operator_guide(self):
        template = (ROOT / "pr-chain.toml").read_text(encoding="utf-8")
        operator_guide = (ROOT / "docs" / "OPERATOR.md").read_text(encoding="utf-8")
        for name, (default, *_rest) in config.TUNING.items():
            value = re.escape(str(default))
            with self.subTest(setting=name):
                self.assertRegex(template, rf"(?m)^#\s*{re.escape(name)}\s*=\s*{value}\s+#")
                self.assertRegex(operator_guide, rf"(?m)^\|\s*`{re.escape(name)}`\s*\|\s*{value}\s*\|")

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
                  patch.object(pc, "STOPFILE", ROOT / "no-stop"),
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

    def test_changed_ui_wait_settings_reach_the_prompt(self):
        with patch.dict(config.CFG.tuning, {
            "ui_screenshot_load_wait_milliseconds": 1200,
            "ui_screenshot_theme_wait_milliseconds": 250,
        }):
            self.assertEqual(pc.ui_waits(), "load=1200,theme=250")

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

    def test_fractional_pending_effect_poll_interval_is_accepted(self):
        self.assertEqual(self.load({"pending_effect_poll_seconds": 0.5}).tuning,
                         {"pending_effect_poll_seconds": 0.5})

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
