"""Issue #348: a step with no PR (pr None) writes no prs/None folder or STATE.json. die(None) keeps its ledger row,
set_state(None) returns {} and writes nothing, state_path(None) makes no folder, `status` lists only PR-number folders,
and the board's BATCH-READY scan skips a folder whose name is a Unicode digit that int() rejects. No gh and no git: sh()
is stubbed; each scenario gets its own work folder."""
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

tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue348--prc"))
atexit.register(shutil.rmtree, tmp, True)
root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
sys.dont_write_bytecode = True


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


pc = load("prchain", root / "bin/pr-chain")
pc.sh = lambda *c, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")  # every gh and git call is a no-op success
pc.cleanup_pr = lambda *a, **k: None  # die() tidies a PR's worktrees; this scratch run has none
board = load("prchainboard", root / "bin/pr-chain-board")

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


def fresh_work(name):
    """A new work folder for one scenario. state_path, cmd_status and batch_ready read WORK at call time."""
    pc.WORK = board.WORK = tmp / name
    (pc.WORK / "prs").mkdir(parents=True)
    return pc.WORK


def write_state(folder, body):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "STATE.json").write_text(json.dumps(body))


def scenario_die_none():
    pc.WORK.mkdir(parents=True, exist_ok=True)  # a real run has the work folder before any ledger row is written
    with contextlib.redirect_stdout(io.StringIO()):
        got = pc.die(None, "ERROR", "gh pr list -R owner/repo: x")
    check("die with no PR returns its status", got, "ERROR")
    check("die with no PR writes no prs/None folder", (pc.WORK / "prs" / "None").exists(), False)
    rows = [json.loads(ln) for ln in pc.LEDGER.read_text().splitlines()] if pc.LEDGER.exists() else []
    check("die with no PR keeps its end row in the ledger",
          [r.get("status") for r in rows if r.get("pr") is None and r.get("stage") == "end"], ["ERROR"])


def scenario_set_state_none():
    fresh_work("set-state")
    with contextlib.redirect_stdout(io.StringIO()):
        got = pc.set_state(None, status="ERROR", why="x")
    check("set_state with no PR returns an empty state", got, {})
    check("set_state with no PR writes no prs/None folder", (pc.WORK / "prs" / "None").exists(), False)


def scenario_state_path_none():
    fresh_work("state-path")
    pc.state_path(None)
    check("state_path with no PR makes no prs/None folder", (pc.WORK / "prs" / "None").exists(), False)


def scenario_status_stray_folder():
    fresh_work("status")
    write_state(pc.WORK / "prs" / "12", {"status": "AWAIT-HUMAN", "head": "abc123def"})
    write_state(pc.WORK / "prs" / "None", {"status": "ERROR", "why": "stray"})
    check("pr_state_files lists only the PR-number folder", [sp.parent.name for sp in pc.pr_state_files()], ["12"])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pc.cmd_status(None)
    check("status lists PR 12 and nothing for the stray folder", [ln[:5] for ln in buf.getvalue().splitlines() if ln.startswith('#')], ["#  12"])


def scenario_status_names_stranded_issue():
    fresh_work("status-stranded-issue")
    write_state(pc.WORK / "issues" / "82", {
        "why": "cannot resume issue #82: checkpoint configuration version does not match"
    })
    write_state(pc.WORK / "prs" / "419", {
        "why": "cannot resume parked PR #419: checkpoint configuration version does not match"
    })
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        pc.cmd_status(None)
    output = buf.getvalue()
    check("status names stranded issue 82 and PR 419",
          "stranded checkpoint: issue #82" in output and "stranded checkpoint: PR #419" in output, True)


def scenario_adopt_checkpoint_records_current_configuration():
    work = fresh_work("adopt-checkpoint")
    write_state(work / "issues" / "82", {"why": "checkpoint configuration version does not match"})
    write_state(work / "prs" / "419", {"why": "checkpoint configuration version does not match"})
    previous_config = pc.config.SHARED_CONFIG
    previous_version = pc.chain_engine.shared_steps.checkpoint_config_version
    pc.config.SHARED_CONFIG = {}
    pc.chain_engine.shared_steps.checkpoint_config_version = lambda _manifest: "current-version"
    try:
        pc.cmd_adopt_checkpoint(types.SimpleNamespace(kind="issue", number=82))
        pc.cmd_adopt_checkpoint(types.SimpleNamespace(kind="pr", number=419))
    finally:
        pc.config.SHARED_CONFIG = previous_config
        pc.chain_engine.shared_steps.checkpoint_config_version = previous_version
    issue = json.loads((work / "issues" / "82" / "STATE.json").read_text())
    pr = json.loads((work / "prs" / "419" / "STATE.json").read_text())
    check("adoption records the current configuration for issue and PR",
          issue.get("checkpoint_adopted_config_version") == "current-version"
          and pr.get("checkpoint_adopted_config_version") == "current-version", True)
    check("adoption clears the stranded mismatch reason",
          "checkpoint configuration version does not match" not in issue.get("why", "")
          and "checkpoint configuration version does not match" not in pr.get("why", ""), True)


def scenario_board_batch_ready():
    work = fresh_work("board")
    write_state(work / "prs" / "12", {"status": "BATCH-READY", "head": "abc123def"})
    write_state(work / "prs" / "²", {"status": "BATCH-READY", "head": "fff"})  # str.isdigit() is True for this name, int() is not
    check("board BATCH-READY scan lists PR 12 and skips the Unicode digit folder", board.batch_ready(), [12])


def scenario_doctor_issue_folder():
    work = fresh_work("doctor")
    pc.DOCTOR = work / "doctor.json"
    pc.LEDGER = work / "ledger.jsonl"
    write_state(work / "issues" / "²", {"status": "BUILD-FAILED"})
    pc.doctor()
    check("doctor skips a non-ASCII issue folder", pc.DOCTOR.exists(), True)


for name, fn in [("die with no PR", scenario_die_none), ("set_state with no PR", scenario_set_state_none),
                 ("state_path with no PR", scenario_state_path_none), ("status with a stray folder", scenario_status_stray_folder),
                 ("status names stranded issue", scenario_status_names_stranded_issue),
                 ("adopt checkpoint for issue and PR", scenario_adopt_checkpoint_records_current_configuration),
                 ("board BATCH-READY scan", scenario_board_batch_ready), ("doctor issue folder", scenario_doctor_issue_folder)]:
    scenario(name, fn)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall issue 348 checks passed")
sys.exit(1 if fails else 0)
