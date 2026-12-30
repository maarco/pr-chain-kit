"""Earlier review findings cannot overrule the current issue in review or fix briefs."""
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile
import types

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-1032-briefs-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
chain_steps = __import__("chain_steps")
source = ROOT / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("prchain_issue_1032", str(source))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_1032", loader))
sys.modules["prchain_issue_1032"] = pc
loader.exec_module(pc)

HEAD = "a" * 40
MAIN = "b" * 40
FINDINGS = [
    "- P2 old.py:1 - asks for retired behavior",
    "- P2 old.py:2 - repeats retired behavior",
]
ISSUE_RULE = (
    "The issue text in `issues.md` decides. A finding that asks for something the issue text does not ask for, "
    "or contradicts it, is void: name it in the verdict under `Earlier findings:` as `void: <line of issues.md>` "
    "and do not fail for it. If a fixer receives such a finding, answer `DISPUTE` with that issue line instead of "
    "changing code."
)


class StopAfterFixBrief(RuntimeError):
    pass


def get_briefs(with_history):
    pc.WORK = TMP / ("history" if with_history else "no-history") / "work"
    pc.WORK.mkdir(parents=True, exist_ok=True)
    pc.DRY = False
    pc.pr_info = lambda _pr: {
        "state": "OPEN", "isCrossRepository": False, "headRefName": "topic", "headRefOid": HEAD,
        "title": "fixture", "body": "", "author": {"login": "owner"}, "files": [],
        "closingIssuesReferences": [],
    }
    pc.branch_head = lambda _info: HEAD
    pc.fetch = lambda _info: MAIN
    pc.needs_main = lambda _head, _main: False
    pc.contains_main = lambda _head, _main: True
    pc.make_wt = lambda wt, _head: pathlib.Path(wt).mkdir(parents=True, exist_ok=True)
    pc.read_only_worktree_changed = lambda _wt, _head: False
    pc.issues_text = lambda _info: "Current issue: implement behavior B."
    pc.write_open_issues = lambda _directory: None
    pc.drop_wt = lambda _wt: None
    pc.ledger = lambda **_row: None
    pc.self_changed = lambda _wt, _head: False
    pc.ci_evidence = lambda _head, include_attention=False: ("CI evidence", [])
    pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=1, stdout="", stderr="")
    pc.set_state = lambda *_args, **_kwargs: None
    pc.log = lambda _text: None
    pc.state_path = lambda _pr: pc.WORK / "STATE.json"
    pc.finding_history = lambda _pr, limit=15: FINDINGS if with_history else []

    briefs = {}

    def capture_review(_role, _model, brief_path, _cwd, outdir, _pr):
        briefs["review"] = pathlib.Path(brief_path).read_text()
        pathlib.Path(outdir, "verdict.md").write_text(
            f"FAIL\nhead {HEAD}\nFindings:\n- P2 old.py:1 - asks for retired behavior\n"
        )
        return {}

    pc.run_agent = capture_review
    ctx = types.SimpleNamespace(
        pc=pc, pr=1032, rested=2 if with_history else 1, prev={}, counts={"rounds": 1},
        a=types.SimpleNamespace(review_model="reviewer", fix_model="fixer", no_post=False),
        src="", extra="", class_note="", last_fix="the last fixer pushed nothing", fixed_in=None,
        head=HEAD, vp=None, verdict=None, covered=False, carried=False, prev_key=None, red_bad=None,
        first_head=HEAD, st0={}, why="",
    )
    chain_steps.round_setup(ctx, {})
    assert chain_steps.agent_review(ctx, {"role": "review"}) == "fail"

    def capture_fix(_role, _model, brief_path, _cwd, _outdir, _pr):
        briefs["fix"] = pathlib.Path(brief_path).read_text()
        raise StopAfterFixBrief

    pc.run_agent = capture_fix
    try:
        chain_steps.agent_fix(ctx, {"role": "fix"})
    except StopAfterFixBrief:
        pass
    else:
        raise AssertionError("fix brief capture did not stop after rendering")
    return briefs


failures = []


def check(name, passed):
    if passed:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name}")
        failures.append(name)


with_history = get_briefs(True)
review = with_history["review"]
fix = with_history["fix"]
check("review brief puts current-issue guidance after both earlier findings",
      ISSUE_RULE in review and all(review.index(finding) < review.index(ISSUE_RULE) for finding in FINDINGS))
check("review brief keeps the class-of-defect rule for remaining findings",
      "Treat them as ONE class of defect. FAIL unless the design closes the whole class" in review)
check("fix brief carries the same stale-finding dispute rule", ISSUE_RULE in fix)

without_history = get_briefs(False)
check("no-history review brief has no stale-finding guidance", ISSUE_RULE not in without_history["review"])
check("no-history fix brief has no stale-finding guidance", ISSUE_RULE not in without_history["fix"])

if failures:
    raise SystemExit(1)
print("issue 1032 stale-finding briefs: ok")
