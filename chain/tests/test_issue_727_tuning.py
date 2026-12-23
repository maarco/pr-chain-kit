"""#727: every count, cap, wait time and time limit is a named [tuning] setting, declared once in chain/config.py."""
import ast
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue727_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
import config  # noqa: E402

# name: the v0.1.27 value (resume_prs_per_pass follows #719: -1, every parked pull request)
DEFAULTS = dict(
    auto_prs_per_pass=1, resume_prs_per_pass=-1, resume_processes=2,
    transient_retry_cap=10, rate_limit_retry_cap=50, issue_reconsider_cap=2,
    batch_land_tries=2, batch_red_cap=2, batch_strike_cap=2,
    fix_agents_estimate=4, ci_minutes_estimate=7.2, fix_minutes_estimate=8.4,
    open_pr_scan_limit=1000, batch_pr_scan_limit=500, ready_pr_scan_limit=200, pick_pr_scan_limit=100,
    pick_issue_scan_limit=500, open_issue_scan_limit=400, link_scan_max_pages=20,
    hot_file_commits=8, followup_days=14, finding_history_limit=15, repeated_findings_limit=5,
    error_tail_chars=3000, build_rest_max_hours=8,
    gh_retry_first_wait_seconds=10, gh_retry_second_wait_seconds=30,
    gh_list_cache_seconds=60, gh_read_cache_seconds=15, gh_links_cache_seconds=600,
    gh_merge_state_cache_seconds=120, gh_unknown_merge_retry_seconds=30,
    build_error_cooldown_seconds=900, legacy_reconsider_window_seconds=86400,
    ci_rerun_wait_seconds=90, ci_poll_seconds=60, ci_wait_minutes=45,
    loop_idle_seconds=20, loop_busy_wait_seconds=10, resume_gap_seconds=180,
    slot_backoff_first_seconds=30, slot_backoff_max_seconds=600,
    janitor_interval_seconds=3600, quiet_stage_minutes=45, lane_status_fresh_hours=3, stale_work_hours=24,
    github_secondary_first_wait_seconds=60, github_secondary_max_wait_seconds=900,
    github_min_block_seconds=60, github_corrupt_block_seconds=60, github_low_water_fraction=0.10,
    label_retry_seconds=3600, lock_wait_seconds=60.0, heartbeat_retry_seconds=30.0,
    environment_refresh_seconds=900, environment_stale_seconds=2700,
    board_cache_seconds=60, board_table_cache_seconds=5, board_pick_cache_seconds=180,
    board_stale_max_seconds=600, board_settled_checks_cache_seconds=600,
    price_table_max_age_seconds=86400, price_table_retry_seconds=3600, price_age_warning_days=30,
    git_timeout_seconds=60, git_push_timeout_seconds=300, command_timeout_seconds=300,
    gh_call_timeout_seconds=300, gh_quick_timeout_seconds=30, gh_auth_timeout_seconds=20,
    gh_api_timeout_seconds=60, gh_diff_timeout_seconds=90, gh_log_timeout_seconds=120,
    gh_slow_timeout_seconds=180, npm_install_timeout_seconds=900, node_check_timeout_seconds=30,
    fold_timeout_floor_seconds=900, land_timeout_seconds=1500, term_shots_timeout_seconds=1800,
    ui_stack_timeout_seconds=1200, janitor_timeout_seconds=120, process_scan_timeout_seconds=60,
    report_timeout_seconds=120, board_pick_timeout_seconds=120, http_timeout_seconds=60,
    agent_probe_timeout_seconds=8, signing_timeout_seconds=10, remote_cleanup_timeout_seconds=30,
    agent_start_timeout_seconds=10, service_query_timeout_seconds=5, worker_scan_timeout_seconds=5,
    container_command_timeout_seconds=15, container_cleanup_timeout_seconds=8, container_logs_timeout_seconds=10,
    container_worker_timeout_seconds=3600, worker_stop_timeout_seconds=25, checkpoint_stop_timeout_seconds=5.0,
)

SCANNED = ("chain/*.py", "bin/pr-chain", "bin/pr-chain-loop", "bin/pr-chain-board", "bin/worktree-janitor")
NAME = re.compile(r"(timeout|wait|ttl|cooldown|window|cap|limit|max|min|tries|retry|retries|seconds|secs|minutes|days|hours|"
                  r"agents|slots|idle|strikes|reds|first|block|water|commits|sizes|interval|age|bytes|depth|pages|delay|grace|stale)",
                  re.I)
CALLS = {"sleep", "wait", "join", "result", "communicate", "settimeout", "nap"}


def _number(node):
    """A literal number, or arithmetic / a tuple made of them; 0 is never a limit."""
    if isinstance(node, ast.UnaryOp):
        return _number(node.operand)
    if isinstance(node, ast.BinOp):
        return _number(node.left) and _number(node.right)
    if isinstance(node, (ast.Tuple, ast.List)):
        return bool(node.elts) and all(_number(e) for e in node.elts)
    return isinstance(node, ast.Constant) and type(node.value) in (int, float) and node.value != 0


def scan(source):
    """(line, "what=value") for every hardcoded count, cap, wait or time limit the source holds."""
    found = []

    def hit(node, what, value):
        found.append((node.lineno, f"{what}={ast.unparse(value)}"))

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            for kw in node.keywords:
                if kw.arg and _number(kw.value) and (NAME.search(kw.arg) or (kw.arg == "default" and fn == "add_argument")):
                    hit(node, kw.arg, kw.value)
            if fn in CALLS and node.args and _number(node.args[0]):
                hit(node, fn, node.args[0])
            if fn == "range" and node.args and _number(node.args[-1]) and ast.unparse(node.args[-1]) not in ("1", "2"):
                hit(node, "range", node.args[-1])
            if fn in ("min", "max"):
                for arg in node.args:
                    if _number(arg) and ast.unparse(arg) not in ("1", "2", "3"):
                        hit(node, fn, arg)
        elif isinstance(node, ast.Compare):
            if re.search(r"time|age|elapsed|since|tries|attempt|retr|count|deadline|monotonic|streak|rounds", ast.unparse(node), re.I):
                for side in [node.left, *node.comparators]:
                    if _number(side) and ast.unparse(side) not in ("1", "2"):
                        hit(node, "compare", side)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                name = getattr(target, "id", getattr(target, "attr", ""))
                if NAME.search(name) and _number(node.value):
                    hit(node, name, node.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            positional = a.posonlyargs + a.args
            pairs = list(zip(positional[len(positional) - len(a.defaults):], a.defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
            for arg, default in pairs:
                if default is not None and _number(default) and NAME.search(arg.arg):
                    hit(node, f"{node.name}({arg.arg})", default)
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


class EveryNumberIsASetting(unittest.TestCase):
    def test_source_holds_no_hidden_number(self):
        found, used = [], set()
        for pattern in SCANNED:
            for path in sorted(ROOT.glob(pattern)):
                name = path.relative_to(ROOT).as_posix()
                for line, entry in scan(path.read_text(encoding="utf-8")):
                    if (name, entry) in FIXED:
                        used.add((name, entry))
                    else:
                        found.append(f"{name}:{line}: {entry}")
        self.assertEqual(found, [], "hardcoded: add a setting to config.TUNING, or a reason to FIXED")
        self.assertEqual(sorted(set(FIXED) - used), [], "FIXED entries that no longer match anything")

    def test_the_scan_sees_each_kind(self):
        source = "X_CAP = 4\ndef f(timeout=9): time.sleep(7)\nrun(timeout=3 * 60)\nfor _ in range(6): pass\n"
        self.assertEqual({entry for _, entry in scan(source)},
                         {"X_CAP=4", "f(timeout)=9", "sleep=7", "timeout=3 * 60", "range=6"})

    def test_defaults_are_todays_values(self):
        self.assertEqual({name: row[0] for name, row in config.TUNING.items()}, DEFAULTS)
        for name, value in DEFAULTS.items():
            self.assertIs(type(config.TUNING[name][0]), type(value), name)

    def test_every_setting_is_read_by_the_code(self):
        text = "".join(path.read_text(encoding="utf-8") for pattern in SCANNED for path in ROOT.glob(pattern))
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

            def run_chain(_globals, number, _args, **_kwargs):
                started.append(number)
                return "IDLE"

            with (patch.object(sys, "argv", ["pr-chain", *args]), patch.object(pc, "WORK", work),
                  patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                  patch.object(pc.CFG, "land_mode", "pr"), patch.object(pc, "backup_config"),
                  patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
                  patch.object(pc, "exclusion", return_value=None),
                  patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                  patch.object(pc, "parked_pr_resume_candidates", return_value=[], create=True),
                  patch.object(pc.chain_engine.shared_steps, "parked_pr_resume_candidates", return_value=[]),
                  patch.object(pc, "run_chain", run_chain.__get__({})), patch("builtins.print")):
                pc.main()
            return sorted(started)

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
                  patch.object(pc, "_run_workflow", side_effect=lambda *a, **k: ran.append(1) or "DONE")):
                pc.main()
            self.assertEqual(len(ran), laps, args)

    def test_ci_poll_wait(self):
        waits = []
        with (patch.dict(config.CFG.tuning, {"ci_poll_seconds": 7}), patch.object(pc, "DRY", False),
              patch.object(pc, "pr_checks", side_effect=[OSError("x"), {"headRefOid": "new"}]),
              patch.object(pc.time, "sleep", waits.append)):
            self.assertEqual(pc.wait_ci(1, "old"), "HEAD-MOVED")
        self.assertEqual(waits, [7])

    def test_command_time_limit(self):
        with patch.dict(config.CFG.tuning, {"command_timeout_seconds": 11}), patch.object(pc, "_spawn") as spawn:
            pc.sh("true")
        self.assertEqual(spawn.call_args.kwargs["timeout"], 11)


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
