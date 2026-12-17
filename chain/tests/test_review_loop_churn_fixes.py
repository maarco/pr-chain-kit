"""Regression tests for review-loop churn fixes across both py and flow engines.

Covers:
1. finding_key(): distinct defects in the same file, ignoring P3 notes when blocking findings exist,
   extensionless paths, and normalizing volatile line numbers / SHAs / /tmp paths.
2. same_findings: validating and pushing a ready review-fix worktree before ending RESTING.
3. fold(): sizing the outer fold.py timeout from configured [[merge_checks]] timeouts.
4. DISPUTE on synthetic findings: rerun a known main flake once or stop at the human gate.
5. Direct-script CI logs in ci_findings(), failed_test_ids(), and main_flake_rerun().
6. post_verdict(): allowing verdict flips (FAIL <-> PASS) at the same head while suppressing duplicates.
"""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import types

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="churn-fixes--"))
atexit.register(shutil.rmtree, TMP, True)

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_PYTHON"] = sys.executable
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "wt")

fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


def load_pc(tag):
    mod_name = f"prchain_{tag}"
    loader = importlib.machinery.SourceFileLoader(mod_name, str(ROOT / "bin/pr-chain"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(mod_name, loader))
    loader.exec_module(mod)
    work = TMP / f"work-{tag}"
    work.mkdir(parents=True, exist_ok=True)
    mod.WORK = work
    mod.WT_ROOT = TMP / f"wt-{tag}"
    mod.WT_ROOT.mkdir(parents=True, exist_ok=True)
    mod.CLAIMS = work / "claims"
    mod.LEDGER = work / "ledger.jsonl"
    mod.STOPFILE = work / "STOP"
    mod.FOLD_LOCKS = work / "fold-locks"
    mod.DRY = False
    mod.log = lambda _msg: None
    return mod


# ---------------------------------------------------------------- 1. finding_key()
pc1 = load_pc("finding_key")

v_completed = (
    "FAIL\nhead a16a9ee\nFindings:\n"
    "- P1 chain/recovery.py:210 - malformed completed record crashes recovery - corrupt completed json - pytest failed\n"
)
v_running = (
    "FAIL\nhead b27b0ff\nFindings:\n"
    "- P2 chain/recovery.py:118 - malformed running record accepted as successful - invalid output boundary - probe failed\n"
)
check("finding_key: distinct defects in same file do not collide",
      pc1.finding_key(v_completed) != pc1.finding_key(v_running), True)

v_timeout_p3 = (
    "FAIL\nFindings:\n"
    "- P1 chain/tests/test_recovery.py:55 - timeout probe hangs under load - slow host - pytest failed\n"
    "- P3 chain/recovery.py:88 - docstring could mention zombie state - docs - none\n"
)
v_zombie_p3 = (
    "FAIL\nFindings:\n"
    "- P1 chain/recovery.py:140 - zombie process mistaken for live agent - dead child - probe failed\n"
    "- P3 chain/tests/test_recovery.py:22 - test helper naming nit - cosmetic - none\n"
)
v_zombie_only = (
    "FAIL\nFindings:\n"
    "- P1 chain/recovery.py:140 - zombie process mistaken for live agent - dead child - probe failed\n"
)
check("finding_key: P3 notes ignored when blocking findings exist",
      pc1.finding_key(v_zombie_p3), pc1.finding_key(v_zombie_only))
check("finding_key: shared P3 files do not make distinct P1 defects collide",
      pc1.finding_key(v_timeout_p3) != pc1.finding_key(v_zombie_p3), True)

v_shifted_1 = (
    "FAIL\nFindings:\n"
    "- P1 chain/recovery.py:210 - malformed completed record crashes recovery at a16a9ee in /tmp/batch--pr103-111/wt - state A - cmd A\n"
)
v_shifted_2 = (
    "FAIL\nFindings:\n"
    "- P1 chain/recovery.py:249 - malformed completed record crashes recovery at b27b0ff in /tmp/batch--pr103-999/wt - state B - cmd B\n"
)
check("finding_key: same defect matches across shifted lines, SHAs, and /tmp paths",
      pc1.finding_key(v_shifted_1), pc1.finding_key(v_shifted_2))

v_ext_1 = "FAIL\nFindings:\n- P1 bin/pr-chain:821 - post_verdict skips flipped verdict - body fix - probe\n"
v_ext_1_moved = "FAIL\nFindings:\n- P1 bin/pr-chain:864 - post_verdict skips flipped verdict - body fix - probe\n"
v_ext_2 = "FAIL\nFindings:\n- P1 bin/pr-chain:1275 - fold outer timeout hardcoded - slow checks - probe\n"
check("finding_key: extensionless path matches across shifted line numbers",
      pc1.finding_key(v_ext_1), pc1.finding_key(v_ext_1_moved))
check("finding_key: distinct defects in extensionless file do not collide",
      pc1.finding_key(v_ext_1) != pc1.finding_key(v_ext_2), True)

v_http_404 = "FAIL\nFindings:\n- P1 chain/api.py:10 - expected HTTP 404 response - GET /missing - probe\n"
v_http_200 = "FAIL\nFindings:\n- P1 chain/api.py:20 - expected HTTP 200 response - GET /missing - probe\n"
check("finding_key: numeric details in distinct summaries do not collide",
      pc1.finding_key(v_http_404) != pc1.finding_key(v_http_200), True)

v_fold_1 = (
    "FAIL\nhead 1111111\nFindings:\n"
    "- P1 fold:0 - tests fail once origin/main is merged into this branch - merge origin/main, reproduce, fix\n"
    "    OSError: [Errno 122] Disk quota exceeded: '/tmp/batch--pr103-aaa111/wt'\n"
)
v_fold_2 = (
    "FAIL\nhead 2222222\nFindings:\n"
    "- P1 fold:0 - tests fail once origin/main is merged into this branch - merge origin/main, reproduce, fix\n"
    "    OSError: [Errno 122] Disk quota exceeded: '/tmp/batch--pr103-bbb222/wt'\n"
)
check("finding_key: repeated synthetic fold failures match despite volatile /tmp paths",
      pc1.finding_key(v_fold_1), pc1.finding_key(v_fold_2))

check("finding_key: Follow-up section still ignored",
      pc1.finding_key("FAIL\nFindings:\n- P1 a.py:1 - bug - t - c\nFollow-up:\n- P2 b.py:2 - old - t - c\n"),
      pc1.finding_key("FAIL\nFindings:\n- P1 a.py:1 - bug - t - c\n"))


# ---------------------------------------------------------------- scenario helper for engine parity tests
def run_engine_scenario(engine, tag, *, reviews=(), fixes=(), fold_red=False, red_seq=(), rerun_seq=(),
                        red_clears_on_rerun=False, main_flake_after_fix=False,
                        ready_review_fix_rounds=(), blocked_review_fix_rounds=(),
                        unique_keys=False):
    pc = load_pc(f"{engine}_{tag}")
    pc.CHECKS = (*pc.CHECKS, "CodeQL")
    pr = 103
    state = {"head": "h0", "n": 0}
    info = {
        "number": pr, "state": "OPEN", "files": [{"path": "chain/recovery.py"}],
        "author": {"login": "owner"}, "isCrossRepository": False, "headRefName": "fix-branch",
        "title": "t", "body": "",
    }
    pc.pr_info = lambda _pr: info
    pc.branch_head = lambda _info: state["head"]
    pc.live_head = lambda _pr: state["head"]
    pc.fetch = lambda _info: "main0"
    pc.claim = lambda _pr: True
    pc.release = lambda _pr: None
    pc.cleanup_pr = lambda _pr, force=False: None
    pc.chain_label = lambda _pr, _want: None
    pc.sh = lambda *c, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")
    pc.gate_findings = lambda _pr: []
    pc.ci_pending = lambda _pr, _h: False
    pc.main_flake_rerun = lambda _pr, _h, _bad: False
    pc.carried_pass = lambda _pr, _h, review=False: None
    pc.wait_ci = lambda _pr, _h, minutes=45: "GREEN"
    pc.land = lambda _pr, _h, _rev: "MERGED"

    fold_flag = [fold_red]

    def fake_fold(_pr, _info):
        if fold_flag[0]:
            raise pc.FoldRed("FAIL chain/tests/test_recovery.py")
        return state["head"]

    pc.fold = fake_fold

    review_q = list(reviews)
    fix_q = list(fixes)
    red_q = list(red_seq)
    rerun_q = list(rerun_seq)
    fix_calls = []
    rerun_calls = []
    review_extras = []
    vcount = [0]

    def write_verdict(v, body):
        vcount[0] += 1
        vp = pc.WORK / "prs" / str(pr) / f"v-{vcount[0]}.md"
        vp.parent.mkdir(parents=True, exist_ok=True)
        vp.write_text(f"{v}\nhead {state['head']}\nFindings:\n{body}\n")
        return vp

    def fake_review(_pr, rnd, kind, _model, _post, old=None, extra="", fix_too=False):
        review_extras.append(extra)
        kd, v, body = review_q.pop(0)
        assert kd == kind, (tag, kd, kind)
        rdir = pc.WORK / "prs" / str(pr) / f"r{rnd}-review"
        rdir.mkdir(parents=True, exist_ok=True)
        if fix_too and rnd in ready_review_fix_rounds:
            (rdir / "fix-report.md").write_text("Applied fix.\nFIXED\n")
        elif fix_too and rnd in blocked_review_fix_rounds:
            (rdir / "fix-report.md").write_text("Cannot fix.\nBLOCKED\n")
        return v, write_verdict(v, body), state["head"]

    def fake_fix(_pr, rnd, _model, _vp, head, _last, done_in=None, prompt="fix.md"):
        fix_calls.append({"rnd": rnd, "head": head, "done_in": done_in, "prompt": prompt})
        outcome = fix_q.pop(0) if fix_q else ("NONE", "no fix queued")
        kind, detail = outcome
        if kind == "PUSH":
            state["n"] += 1
            state["head"] = f"h{state['n']}"
            return state["head"], detail
        if kind == "DISPUTE":
            return "DISPUTE", detail
        return None, detail

    def fake_ci_red(_pr, _head):
        if red_clears_on_rerun and rerun_calls:
            return []
        if not red_q:
            return []
        return red_q.pop(0) if len(red_q) > 1 else red_q[0]

    def fake_ci_rerun(_pr, head, bad, why=""):
        rerun_calls.append({"head": head, "bad": bad, "why": why})
        return bool(rerun_q.pop(0)) if rerun_q else False

    def fake_ci_findings(_pr, rnd, head, bad):
        names = ", ".join(c.get("name") or c.get("context") or "ci" for c in bad)
        return write_verdict("FAIL", f"- P1 ci:0 - required CI check `{names}` is red at this head - reproduce")

    pc.review = fake_review
    pc.fix = fake_fix
    pc.ci_red = fake_ci_red
    pc.ci_rerun = fake_ci_rerun

    def fake_main_flake(_pr, head, bad):
        if main_flake_after_fix and fix_calls:
            return fake_ci_rerun(_pr, head, bad, why="test also failed on main")
        return False

    pc.main_flake_rerun = fake_main_flake
    pc.ci_findings = fake_ci_findings
    if unique_keys:
        seq = [0]

        def next_key(_text):
            seq[0] += 1
            return f"k{seq[0]}"

        pc.finding_key = next_key

    args = types.SimpleNamespace(
        max_rounds=4, max_audits=2, vision_ok=False, no_gate=False, no_post=True, no_human=False,
        land=True, max_ui=3, review_model="rev", gate_model="gate", addendum_model="gate", escalate_model="gate", ui_model="ui", fix_model="fix",
    )
    prev_engine = os.environ.get("PR_CHAIN_ENGINE")
    os.environ["PR_CHAIN_ENGINE"] = engine
    try:
        status = pc.run_chain(pr, args)
    finally:
        if prev_engine is None:
            os.environ.pop("PR_CHAIN_ENGINE", None)
        else:
            os.environ["PR_CHAIN_ENGINE"] = prev_engine
    st = json.loads(pc.state_path(pr).read_text()) if pc.state_path(pr).exists() else {}
    return status, st, fix_calls, rerun_calls, review_extras, pc


# ---------------------------------------------------------------- 2. same_findings preserves ready review-fix
SAME_BUG = "- P1 chain/recovery.py:210 - malformed completed record crashes recovery - corrupt json - pytest failed"

for eng in ("py", "flow"):
    status, st, fcalls, _rc, _ex, pc_run = run_engine_scenario(
        eng, "same_findings_push_ready",
        reviews=[("review", "FAIL", SAME_BUG), ("review", "FAIL", SAME_BUG)],
        fixes=[("PUSH", "pushed"), ("PUSH", "pushed")],
        ready_review_fix_rounds=(2,),
    )
    expected_dir = pc_run.WORK / "prs" / "103" / "r2-review"
    check(f"[{eng}] same_findings with ready review-fix ends RESTING", status, "RESTING")
    check(f"[{eng}] same_findings validates and pushes ready review-fix via done_in",
          (len(fcalls), fcalls[-1]["done_in"] if len(fcalls) >= 2 else None), (2, expected_dir))
    check(f"[{eng}] same_findings records pushed head in STATE", st.get("head"), "h2")

    status, _st, fcalls, _rc, _ex, pc_fail = run_engine_scenario(
        eng, "same_findings_ready_push_failed",
        reviews=[("review", "FAIL", SAME_BUG), ("review", "FAIL", SAME_BUG)],
        fixes=[("PUSH", "pushed"), ("NONE", "ruff failed"), ("PUSH", "must not run plain fixer")],
        ready_review_fix_rounds=(2,),
    )
    check(f"[{eng}] same_findings failed ready-fix push does not fall back to plain fixer",
          (status, len(fcalls), all(c["done_in"] is not None for c in fcalls)), ("RESTING", 2, True))

    status, _st, fcalls, _rc, _ex, _pc_blk = run_engine_scenario(
        eng, "same_findings_blocked_not_pushed",
        reviews=[("review", "FAIL", SAME_BUG), ("review", "FAIL", SAME_BUG)],
        fixes=[("PUSH", "pushed")],
        blocked_review_fix_rounds=(2,),
    )
    check(f"[{eng}] same_findings does not call fix() when review-fix ended BLOCKED",
          (status, len(fcalls)), ("RESTING", 1))


# ---------------------------------------------------------------- 3. fold() outer timeout
pc3 = load_pc("fold_timeout")
captured_timeouts = []
pc3.fetch = lambda _info: "main0"
pc3.needs_main = lambda _h, _m: True
pc3.heal_train = lambda _train: None
pc3.pr_info = lambda _pr: {"number": 42, "headRefName": "b", "headRefOid": "h1", "isCrossRepository": False}
pc3.branch_head = lambda info: info["headRefOid"]


def capture_fold_sh(*cmd, **kwargs):
    if any("fold.py" in str(arg) for arg in cmd):
        captured_timeouts.append(kwargs.get("timeout"))
    return types.SimpleNamespace(returncode=0, stdout="", stderr="")


pc3.sh = capture_fold_sh
fold_info = {"number": 42, "headRefName": "b", "headRefOid": "h0", "isCrossRepository": False}

pc3.CFG.merge_checks = [{"name": "suite", "match": ["*.py"], "cmd": ["pytest"], "timeout": 1800}]
pc3.fold(42, fold_info)
check("fold: outer timeout covers single 1800s merge_check plus overhead",
      captured_timeouts[-1] >= 1920, True)

pc3.CFG.merge_checks = [
    {"name": "lint", "match": ["*.py"], "cmd": ["ruff"], "timeout": 600},
    {"name": "suite", "match": ["*.py"], "cmd": ["pytest"], "timeout": 1800},
]
pc3.fold(42, fold_info)
check("fold: outer timeout sums multiple merge_checks plus overhead",
      captured_timeouts[-1] >= 2520, True)

pc3.CFG.merge_checks = [{"name": "fast", "match": ["*.py"], "cmd": ["ruff"], "timeout": 60}]
pc3.fold(42, fold_info)
check("fold: outer timeout keeps 900s floor for short merge_checks",
      captured_timeouts[-1], 900)

pc3.CFG.merge_checks = []
pc3.fold(42, fold_info)
check("fold: outer timeout defaults to 900s when no merge_checks configured",
      captured_timeouts[-1], 900)


# ---------------------------------------------------------------- 4. DISPUTE on synthetic findings
CI_TESTS = [{"name": "ci/tests", "detailsUrl": "https://github.com/o/r/actions/runs/10/job/20"}]
CODEQL = [{"name": "CodeQL", "detailsUrl": "https://github.com/o/r/runs/987"}]

for eng in ("py", "flow"):
    status, _st, fcalls, rcalls, _ex, _pc = run_engine_scenario(
        eng, "dispute_ci_rerun_green",
        reviews=[("review", "PASS", "none"), ("gate", "PASS", "none")],
        fixes=[("DISPUTE", "cannot reproduce locally; flake")] * 4,
        red_seq=[CI_TESTS],
        rerun_seq=[True],
        red_clears_on_rerun=True,
        main_flake_after_fix=True,
        unique_keys=True,
    )
    check(f"[{eng}] DISPUTE on a known main flake reruns failed jobs once and continues when green",
          (status, len(fcalls), len(rcalls)), ("MERGED", 1, 1))

    status, _st, fcalls, rcalls, _ex, _pc = run_engine_scenario(
        eng, "dispute_ci_no_rerun",
        fixes=[("DISPUTE", "cannot reproduce")] * 4,
        red_seq=[CI_TESTS],
        rerun_seq=[False],
        unique_keys=True,
    )
    check(f"[{eng}] DISPUTE on unknown red CI stops at NEEDS-PERSON without rerunning or spawning another fixer",
          (status, len(fcalls), len(rcalls)), ("NEEDS-PERSON", 1, 0))

    status, _st, fcalls, rcalls, _ex, _pc = run_engine_scenario(
        eng, "dispute_codeql",
        fixes=[("DISPUTE", "CodeQL false positive")] * 4,
        red_seq=[CODEQL],
        rerun_seq=[True],
        unique_keys=True,
    )
    check(f"[{eng}] DISPUTE on CodeQL stops at NEEDS-PERSON without rerunning or spawning another fixer",
          (status, len(fcalls), len(rcalls)), ("NEEDS-PERSON", 1, 0))

    status, _st, fcalls, rcalls, _ex, _pc = run_engine_scenario(
        eng, "dispute_fold_red",
        fixes=[("DISPUTE", "main fails the same way")] * 4,
        fold_red=True,
        unique_keys=True,
    )
    check(f"[{eng}] DISPUTE on fold-red stops at NEEDS-PERSON without spawning a second fixer",
          (status, len(fcalls)), ("NEEDS-PERSON", 1))

    status, _st, fcalls, _rc, extras, _pc = run_engine_scenario(
        eng, "dispute_model_review",
        reviews=[("review", "FAIL", SAME_BUG), ("review", "PASS", "none"), ("gate", "PASS", "none")],
        fixes=[("DISPUTE", "verified false positive with probe")],
        unique_keys=True,
    )
    check(f"[{eng}] DISPUTE on model review still routes evidence to next reviewer",
          (status, len(fcalls), len(extras) >= 2 and "verified false positive" in extras[1]), ("MERGED", 1, True))


# ---------------------------------------------------------------- 5. direct-script CI log parsing
pc5 = load_pc("ci_direct_script")
(pc5.WORK / "prs" / "55").mkdir(parents=True, exist_ok=True)
pc5.state_path(55).write_text("{}")

SCRIPT_LOG = (
    'tests (ubuntu-latest, 3.13)\tTests\t2026-12-01T10:00:00.0Z   if python -B "$t" > "$t.log" 2>&1; '
    'then echo "ok   $t"; else echo "FAIL $t"; tail -40 "$t.log"; fail=1; fi\n'
    "tests (ubuntu-latest, 3.13)\tTests\t2026-12-01T10:00:01.0Z ok   chain/tests/test_flow.py\n"
    "tests (ubuntu-latest, 3.13)\tTests\t2026-12-01T10:00:05.0Z FAIL chain/tests/test_kill_group.py\n"
    "tests (ubuntu-latest, 3.13)\tTests\t2026-12-01T10:00:05.1Z FAIL both leader and child are gone: got True, want False\n"
    "tests (ubuntu-latest, 3.13)\tTests\t2026-12-01T10:00:05.2Z FAILED: both leader and child are gone\n"
)
MAIN_SCRIPT_LOG = (
    "tests (ubuntu-latest, 3.13)\tTests\t2026-12-01T09:00:05.0Z FAIL chain/tests/test_kill_group.py\n"
)
BUILD_ONLY_LOG = (
    "package\tBuild and check\t2026-12-01T10:00:06.0Z Error: build wheel failed\n"
)
LOGS = {"101": SCRIPT_LOG, "201": MAIN_SCRIPT_LOG, "102": BUILD_ONLY_LOG}

pc5.sh = lambda *c, **k: types.SimpleNamespace(
    returncode=0, stderr="", stdout=LOGS.get(c[3], "") if c[:3] == ("gh", "run", "view") else ""
)
bad_script = [{"name": "tests (ubuntu-latest, 3.13)", "detailsUrl": "https://github.com/o/r/actions/runs/101/job/11"}]
vp5 = pc5.ci_findings(55, 1, "a" * 40, bad_script)
txt5 = vp5.read_text()
check("ci_findings: captures direct-script FAIL <file> line",
      "FAIL chain/tests/test_kill_group.py" in txt5, True)
check("ci_findings: captures direct-script FAIL assertion line",
      "FAIL both leader and child are gone: got True, want False" in txt5, True)
check("ci_findings: captures direct-script FAILED: summary line",
      "FAILED: both leader and child are gone" in txt5, True)
check("ci_findings: skips shell echo FAIL $t line and ok lines",
      'echo "FAIL $t"' not in txt5 and "ok   chain/tests/test_flow.py" not in txt5, True)

check("failed_test_ids: extracts direct-script failing test file",
      pc5.failed_test_ids(bad_script), {"chain/tests/test_kill_group.py"})

pc5.gh_json = lambda *a: [{"databaseId": 201, "conclusion": "failure"}]
reruns5 = []
pc5.ci_rerun = lambda pr, head, bad, why="": (reruns5.append(why), True)[1]
pc5.ci_red = lambda pr, head: []
check("main_flake_rerun: reruns direct-script test that also failed on main",
      (pc5.main_flake_rerun(55, "a" * 40, bad_script), len(reruns5)), (True, 1))

LOGS["101"] = SCRIPT_LOG + "tests\tTests\t2026-12-01T10:00:06.0Z FAIL chain/tests/test_new_regression.py\n"
reruns5.clear()
check("main_flake_rerun: does not rerun when PR also fails a test not failing on main",
      (pc5.main_flake_rerun(55, "a" * 40, bad_script), len(reruns5)), (False, 0))

LOGS["101"] = SCRIPT_LOG
reruns5.clear()
mixed_bad = bad_script + [{"name": "package", "detailsUrl": "https://github.com/o/r/actions/runs/102/job/12"}]
check("main_flake_rerun: does not rerun when another failed job has no test ids",
      (pc5.main_flake_rerun(55, "a" * 40, mixed_bad), len(reruns5)), (False, 0))

LOGS["103"] = "job\tstep\t2026-12-01T10:00:00.0Z FAILED tests/unit/test_a.py::test_flaky - assert 1 == 2\n"
LOGS["201"] = MAIN_SCRIPT_LOG + "job\tstep\t2026-12-01T09:00:00.0Z FAILED tests/unit/test_a.py::test_flaky - x\n"
mixed_pytest_bad = [
    {"name": "ci/tests", "detailsUrl": "https://github.com/o/r/actions/runs/103/job/13"},
    {"name": "package", "detailsUrl": "https://github.com/o/r/actions/runs/102/job/12"},
]
reruns5.clear()
check("main_flake_rerun: does not rerun flaky pytest job alongside build-only failure",
      (pc5.main_flake_rerun(55, "a" * 40, mixed_pytest_bad), len(reruns5)), (False, 0))


# ---------------------------------------------------------------- 6. post_verdict() verdict-aware dedupe
pc6 = load_pc("post_verdict")
posts = []
pc6.sh = lambda *c, **k: (posts.append(c), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]

vp6 = TMP / "verdict6.md"
vp6.write_text("FAIL\nhead h1\nFindings:\n- P2 pr.md:1 - fix brief missing - body - check\n")
pc6.post_verdict(61, "review", "h1", "m1", vp6)
pc6.post_verdict(61, "review", "h1", "m1", vp6)
check("post_verdict: duplicate identical FAIL at same head posts once",
      len([c for c in posts if c[:3] == ("gh", "pr", "comment")]), 1)

vp6.write_text("PASS\nhead h1\nFindings:\nnone\n")
pc6.post_verdict(61, "review", "h1", "m1", vp6)
pc6.post_verdict(61, "review", "h1", "m1", vp6)
check("post_verdict: FAIL -> PASS flip at same head posts PASS once",
      len([c for c in posts if c[:3] == ("gh", "pr", "comment")]), 2)

posts.clear()
vp6b = TMP / "verdict6b.md"
vp6b.write_text("PASS\nhead h2\nFindings:\nnone\n")
pc6.post_verdict(62, "review", "h2", "m1", vp6b)
vp6b.write_text("FAIL\nhead h2\nFindings:\n- P1 chain/recovery.py:118 - bug - trigger - probe\n")
pc6.post_verdict(62, "review", "h2", "m1", vp6b)
pc6.post_verdict(62, "review", "h2", "m1", vp6b)
check("post_verdict: PASS -> FAIL flip at same head posts FAIL once",
      len([c for c in posts if c[:3] == ("gh", "pr", "comment")]), 2)


if fails:
    print("\nFAILED: " + ", ".join(fails))
    sys.exit(1)
print("\nall review-loop churn regression checks passed")
