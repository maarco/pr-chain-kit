"""Issue #250: a transient GitHub error (rate limit, 5xx) or a fold timeout does not use up a head's retries; a die() with no
PR writes no prs/None folder; `status` skips a folder whose name is not a PR number. No gh and no git: sh() is stubbed."""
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

tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue250--prc"))
atexit.register(shutil.rmtree, tmp, True)
root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
sys.dont_write_bytecode = True
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)
pc.sh = lambda *c, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")  # every gh and git call is a no-op success
pc.cleanup_pr = lambda *a, **k: None  # die() tidies a PR's worktrees; this scratch run has none

fails = []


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


def read_state(pr):
    return json.loads(pc.state_path(pr).read_text())


def ledger_rows():
    return [json.loads(ln) for ln in pc.LEDGER.read_text().splitlines()] if pc.LEDGER.exists() else []


# The shapes of the why strings the chain really recorded (#250), with the names and numbers made generic.
TRANSIENT_WHYS = [
    "gh pr view 1 -R owner/repo: GraphQL: API rate limit already exceeded for user ID 1.",
    "gh api --paginate repos/owner/repo/pulls: You have exceeded a secondary rate limit. Please wait a few minutes.",
    "gh api --paginate repos/owner/repo/pulls/1/reviews: gh: Server Error (HTTP 502)",
    "gh api repos/owner/repo: HTTP 502",
    "fold.py failed rc=1: Traceback (most recent call last): subprocess.TimeoutExpired: Command ['npm', 'ci'] timed out after 600 seconds",
    "npm ci: timed out after 600 s",
]
# An ordinary failure still uses a retry, and so does a 4xx: the PR or the request is at fault, not the host.
COUNTED_WHYS = [
    "pytest: 3 tests failed in tests/unit/test_thing.py",
    "pytest: integration test timed out after 30 s",
    "gh: Not Found (HTTP 404)",
]


def scenario_transient():
    for i, why in enumerate(TRANSIENT_WHYS):
        pr, head = 1001 + i, f"HEAD{1001 + i}"
        pc.set_state(pr, head=head)
        with contextlib.redirect_stdout(io.StringIO()):
            pc.die(pr, "ERROR", why)
        st = read_state(pr)
        check(f"transient #{i + 1}: ERROR does not use a retry", (st.get("retries") or {}).get(head, 0), 0)
        check(f"transient #{i + 1}: status stays ERROR", st.get("status"), "ERROR")
        check(f"transient #{i + 1}: why says it was transient", "transient" in (st.get("why") or ""), True)
    check("transient #1 keeps its ERROR row in the ledger",
          [r.get("status") for r in ledger_rows() if r.get("pr") == 1001 and r.get("stage") == "end"], ["ERROR"])


def scenario_counted():
    for i, why in enumerate(COUNTED_WHYS):
        pr, head = 2001 + i, f"HEAD{2001 + i}"
        pc.set_state(pr, head=head)
        with contextlib.redirect_stdout(io.StringIO()):
            pc.die(pr, "ERROR", why)
        check(f"ordinary #{i + 1}: ERROR still uses a retry", (read_state(pr).get("retries") or {}).get(head, 0), 1)


def scenario_pr_failure_text():
    # The PR's own failure text can mention a rate limit or an HTTP 500 (a test named for it, a log line). Only a failure
    # of the host's own call counts as transient: a CI-RED, and an ERROR whose text is not a gh or fold failure, still count.
    cases = [("CI-RED", "required checks: RED test_rate_limit_backoff"),
             ("CI-RED", "required checks: RED unit (HTTP 500 from the mock server)"),
             ("ERROR", "pytest: test_retry_after_http_503 failed")]
    for i, (status, why) in enumerate(cases):
        pr, head = 5001 + i, f"HEAD{5001 + i}"
        pc.set_state(pr, head=head)
        with contextlib.redirect_stdout(io.StringIO()):
            pc.die(pr, status, why)
        check(f"PR failure text #{i + 1} ({status}) still uses a retry", (read_state(pr).get("retries") or {}).get(head, 0), 1)


def scenario_pr_zero():
    with contextlib.redirect_stdout(io.StringIO()):
        pc.die(0, "ERROR", "gh pr view 0 -R owner/repo: Could not resolve to a PullRequest")
    check("die with PR 0 writes no prs/0 folder", (pc.WORK / "prs" / "0").exists(), False)


def scenario_bound():
    # A deterministic timeout looks transient too; it must still reach the retry cap instead of looping forever.
    # (Rate limits have their own, larger bound: test_issue_353_limit_never_parks.py.)
    pr, head = 3001, "HEAD3001"
    pc.set_state(pr, head=head)
    with contextlib.redirect_stdout(io.StringIO()):
        for _ in range(40):
            pc.die(pr, "ERROR", TRANSIENT_WHYS[4])
    check("transient errors that never stop still reach the retry cap",
          (read_state(pr).get("retries") or {}).get(head, 0) >= pc.RETRY_CAP, True)


def scenario_no_pr():
    with contextlib.redirect_stdout(io.StringIO()):
        pc.die(None, "ERROR", "gh pr list -R owner/repo: API rate limit already exceeded")
    check("die with no PR writes no prs/None folder", (pc.WORK / "prs" / "None").exists(), False)
    check("die with no PR keeps its end row in the ledger",
          [r.get("status") for r in ledger_rows() if r.get("pr") is None and r.get("stage") == "end"], ["ERROR"])


def scenario_status():
    pc.set_state(4001, status="ERROR", head="H4001", why="ordinary")
    junk = pc.WORK / "prs" / "None"  # a folder left behind by the old die(None) must not crash status
    junk.mkdir(parents=True, exist_ok=True)
    (junk / "STATE.json").write_text(json.dumps({"status": "ERROR", "why": "stray"}))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pc.cmd_status(None)
    check("status lists the numbered PR beside a non-numeric folder", "#4001" in buf.getvalue(), True)


def scenario_unicode_state_folder():
    old_work = pc.WORK
    pc.WORK = tmp / "unicode-state-work"
    try:
        pc.set_state(2, status="AWAIT-HUMAN", head="H2")
        pc.set_state(10, status="BATCH-READY", head="H10")
        junk = pc.WORK / "prs" / "²"
        junk.mkdir(parents=True)
        (junk / "STATE.json").write_text("{}")
        try:
            states = pc.pr_state_files()
        except Exception as e:  # noqa: BLE001 - the regression is an uncaught int() conversion error
            check("state enumeration skips Unicode digit folders", f"{type(e).__name__}: {e}", "no exception")
            return
        check("state enumeration is in numeric PR order", [sp.parent.name for sp in states], ["2", "10"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pc.cmd_status(None)
        check("status lists numbered PRs with a Unicode digit folder present",
              "#   2" in buf.getvalue() and "#  10" in buf.getvalue(), True)
        check("resume note lists numbered PRs with a Unicode digit folder present", pc.resume_note(),
              "no PR moved; still waiting on a person: #2")
        check("batch-ready scan skips Unicode digit folders", list(pc.batch_ready()), [10])
    finally:
        pc.WORK = old_work


for name, fn in [("transient", scenario_transient), ("counted", scenario_counted), ("bound", scenario_bound),
                 ("no PR", scenario_no_pr), ("status", scenario_status),
                 ("Unicode state folder", scenario_unicode_state_folder),
                 ("PR failure text", scenario_pr_failure_text), ("PR 0", scenario_pr_zero)]:
    scenario(name, fn)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall issue 250 checks passed")
sys.exit(1 if fails else 0)
