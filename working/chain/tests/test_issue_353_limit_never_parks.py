"""Issue #353: a GitHub rate limit is the account's budget, not the PR's failure, so it must not park a PR.

die() does not count a rate limit as a retry, up to LIMIT_CAP (50) times at one head, five times the bound for an HTTP 5xx or
a fold timeout (TRANSIENT_CAP, 10). The bound stays so a run that alone spends the whole budget at every try still reaches a
person. A PR's own failure text that merely mentions a rate limit still counts.

`doctor` gives one retry back to a PR an older release parked at its retry cap because of a rate limit (each limit was then
counted as a retry), once, and leaves a PR that a chain/needs-person label holds to the person. No gh and no git: sh() and
the GitHub client are stubbed."""
import fixture_config  # noqa: E402,I001
import atexit
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import types

tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue353-park--prc"))
atexit.register(shutil.rmtree, tmp, True)
root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
os.environ["PR_CHAIN_STATE_DIR"] = str(tmp / "state")
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
sys.dont_write_bytecode = True
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)
pc.sh = lambda *c, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")  # every gh and git call is a no-op success
pc.cleanup_pr = lambda *a, **k: None  # die() tidies a PR's worktrees; this scratch run has none
pc.WORK.mkdir(parents=True, exist_ok=True)

fails = []

# Limit texts the chain really recorded: the guard's own pause (this release), and gh's answers before it.
GUARD_PAUSE = "GitHub rate limit: paused until 21:23 (core, secondary)"
GH_PRIMARY = "/usr/bin/gh pr view 87 -R: GraphQL: API rate limit already exceeded for user ID 1."
GH_SECONDARY = "gh api --paginate repos/owner/repo/pulls: You have exceeded a secondary rate limit. Please wait a few minutes."
HTTP_502 = "gh api repos/owner/repo: HTTP 502"


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


def scenario(name, fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - a crash is one failed check; the other checks still run
        check(f"{name} (no exception)", f"{type(e).__name__}: {e}", "no exception")


def state(pr):
    return json.loads(pc.state_path(pr).read_text())


def retries(pr):
    st = state(pr)
    return (st.get("retries") or {}).get(st.get("head") or "", 0)


def die_times(pr, status, why, times):
    with contextlib.redirect_stdout(io.StringIO()):
        for _ in range(times):
            pc.die(pr, status, why)


def scenario_limits_not_counted():
    for i, (status, why) in enumerate([("FETCH-FAILED", GUARD_PAUSE), ("ERROR", GH_PRIMARY), ("ERROR", GH_SECONDARY)]):
        pr = 101 + i
        pc.set_state(pr, head=f"H{pr}")
        die_times(pr, status, why, 30)  # three times TRANSIENT_CAP: an HTTP 5xx this often would have parked the PR
        check(f"limit #{i + 1}: 30 limits at one head use no retry", retries(pr), 0)
        check(f"limit #{i + 1}: no needs-person label is pending", state(pr).get("chain_label_pending"), "")
        check(f"limit #{i + 1}: the reason says the limit was not counted",
              (state(pr).get("why") or "").startswith(f"transient rate limit, not counted (30 of {pc.LIMIT_CAP} at this head)"),
              True)


def scenario_limit_bound():
    pc.set_state(201, head="H201")
    die_times(201, "ERROR", GH_PRIMARY, pc.LIMIT_CAP)
    check("limits up to LIMIT_CAP use no retry", retries(201), 0)
    die_times(201, "ERROR", GH_PRIMARY, pc.RETRY_CAP)
    check("past LIMIT_CAP a limit counts, so a run that always hits one still reaches a person", retries(201), pc.RETRY_CAP)


def scenario_other_transients_keep_their_bound():
    pc.set_state(301, head="H301")
    die_times(301, "ERROR", HTTP_502, pc.TRANSIENT_CAP + 1)
    check("an HTTP 5xx still counts once past TRANSIENT_CAP", retries(301), 1)
    pc.set_state(302, head="H302")
    with contextlib.redirect_stdout(io.StringIO()):
        for _ in range(pc.TRANSIENT_CAP):
            pc.die(302, "ERROR", HTTP_502)
            pc.die(302, "ERROR", GH_PRIMARY)
        pc.die(302, "ERROR", HTTP_502)
    check("limits do not use up the 5xx allowance, and 5xx errors do not use up the limit allowance",
          ((state(302).get("transient") or {}).get("H302"), (state(302).get("limits") or {}).get("H302"), retries(302)),
          (pc.TRANSIENT_CAP, pc.TRANSIENT_CAP, 1))


def scenario_pr_text_still_counts():
    # Only the host's own gh call or the guard's pause is a limit; the PR's test output naming one is the PR's failure.
    for i, (status, why) in enumerate([("ERROR", "pytest: tests/test_client.py::test_backoff failed: API rate limit exceeded"),
                                       ("CI-RED", "required checks: RED test_secondary_rate_limit_backoff")]):
        pr = 401 + i
        pc.set_state(pr, head=f"H{pr}")
        die_times(pr, status, why, 1)
        check(f"PR failure text #{i + 1} ({status}) naming a rate limit still uses a retry", retries(pr), 1)


def run_doctor(open_prs):
    pc.gh_client = lambda: types.SimpleNamespace(prs=lambda **k: [dict(number=n, labels=[], author={"login": "bot"})
                                                                  for n in open_prs])
    pc.github_lines = lambda: []
    pc.system_temp_warning = lambda *a, **k: None
    pc.run_janitor = lambda: None
    pc.loop_alive = lambda *a: True
    pc.pr_leftovers = lambda n: False
    with contextlib.redirect_stdout(io.StringIO()):
        return pc.doctor()


def scenario_doctor_gives_a_retry_back():
    cap, limit_why = pc.RETRY_CAP, "/home/u/.local/share/mise/shims/gh pr view 10 -R: GraphQL: API rate limit already exceeded"
    pc.set_state(501, status="ERROR", head="H501", retries={"H501": cap, "OLD": 1}, why=GH_PRIMARY, chain_label="")
    pc.set_state(502, status="ERROR", head="H502", retries={"H502": cap}, why="pytest: 3 tests failed", chain_label="")
    pc.set_state(503, status="ERROR", head="H503", retries={"H503": cap}, why=limit_why,
                 chain_label=pc.NEEDS_PERSON_LABEL)
    pc.set_state(504, status="ERROR", head="H504", retries={"H504": 1}, why=GH_PRIMARY, chain_label="")
    pc.set_state(505, status="FETCH-FAILED", head="H505", retries={"H505": cap}, why=GUARD_PAUSE,
                 chain_label_pending=pc.NEEDS_PERSON_LABEL)
    rows = run_doctor([501, 502, 503, 504, 505])
    check("doctor: a PR parked at its cap by a limit gets one retry back", retries(501), cap - 1)
    check("doctor: that PR's other heads are untouched", state(501)["retries"].get("OLD"), 1)
    check("doctor: its reason says why, and keeps the old one",
          (state(501)["why"].startswith("doctor: parked by a GitHub rate limit, not by the PR"), GH_PRIMARY in state(501)["why"]),
          (True, True))
    check("doctor: a pending needs-person label is withdrawn with it", (retries(505), state(505).get("chain_label_pending")),
          (cap - 1, ""))
    check("doctor: a PR parked by its own failure stays parked", retries(502), cap)
    check("doctor: a PR under its cap is left alone", retries(504), 1)
    check("doctor: a PR held by the needs-person label stays held", (retries(503), state(503).get("chain_label")),
          (cap, pc.NEEDS_PERSON_LABEL))
    by_pr = {r.get("pr"): r for r in rows}
    check("doctor: one limit-parked row per released PR", sorted(n for n, r in by_pr.items() if r["kind"] == "limit-parked"),
          [501, 505])
    check("doctor: the label-held PR is listed for a person",
          (by_pr.get(503) or {}).get("kind") == "needs-you" and pc.NEEDS_PERSON_LABEL in (by_pr.get(503) or {}).get("what", ""),
          True)
    ledger = [json.loads(ln) for ln in pc.LEDGER.read_text().splitlines()]
    check("doctor: each release is in the ledger",
          sorted(r["pr"] for r in ledger if r.get("stage") == "doctor" and r.get("kind") == "limit-parked"), [501, 505])
    run_doctor([501, 502, 503, 504, 505])
    check("doctor: the retry is given back once, not on every lap", (retries(501), retries(505)), (cap - 1, cap - 1))
    with contextlib.redirect_stdout(io.StringIO()):
        pc.die(501, "ERROR", "pytest: 3 tests failed")
    run_doctor([501, 502, 503, 504, 505])
    check("doctor: a released PR that then fails on its own is parked again and stays parked", retries(501), cap)


for name, fn in [("limits not counted", scenario_limits_not_counted), ("limit bound", scenario_limit_bound),
                 ("other transients", scenario_other_transients_keep_their_bound),
                 ("PR text", scenario_pr_text_still_counts), ("doctor", scenario_doctor_gives_a_retry_back)]:
    scenario(name, fn)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall #353 limit-parking checks passed")
sys.exit(1 if fails else 0)
