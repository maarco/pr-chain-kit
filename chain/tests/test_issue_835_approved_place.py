"""#835: a pull request that a person approved lands also when every place is taken, and before any new issue.

Every step is the real `pr-chain` command on real shared claims and the real capacity registry. Only GitHub, the review,
the build and the merge itself are stand-ins.
"""
import fixture_config  # noqa: F401,I001

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import test_issue_772_settled_handover as settled
import test_shared_transport_cli as bench

ROOT = Path(__file__).resolve().parents[2]
APPROVED, HOLDER, ISSUE = 81, 82, 90
GATE_AT, LABELED_AT, EARLIER = "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", "2026-01-01T09:00:00Z"
SCENARIOS = ("resume", "free-thread", "no-local-save", "refused-elsewhere", "finished-checks-elsewhere", "waits-for-ci",
             "not-approved", "moved-head", "moves-after-the-place", "last-save-lost")


def prepare(root):
    """One place in all: #82 keeps it while its checks run, #81 waits for a person, and #90 is a new issue."""
    bare, checkout, config, ssh, heads = settled.prepare(root, 2)
    path = config.parent / "workflow.json"
    flow = json.loads(path.read_text(encoding="utf-8"))
    flow["limits"]["prs_at_once"]["value"] = 1
    nodes = flow["nodes"]
    nodes["select"]["next"]["issue"] = "pick_issue"
    nodes["pick_issue"] = {**settled.STOCK["nodes"]["shared_pick_issue"], "next": {
        "picked": "claim", "pr_fallback": "candidate", "none_free": "IDLE", "build_disabled": "IDLE", "unavailable": "CLAIMED",
        "unresolved": "RECOVERY-RETRY", "error": "ERROR"}}
    nodes["claim"]["next"]["issue_acquired"] = "issue_verify"
    nodes["issue_verify"] = {"do": "shared_issue_verify", "next": {
        "verified": "DONE", "lost": "CLAIMED", "error": "RECOVERY-RETRY", "capacity_full": "IDLE"}}
    nodes["begin"]["next"]["ok"] = "gate"
    nodes["gate"] = {"do": "issue_835_gate", "next": {"posted": "AWAIT-HUMAN", "other": "checks"}}
    nodes["dispatch"]["next"]["resume_land_try"] = nodes["dispatch"]["next"]["resume_land_audit"] = "land"
    nodes["land"] = {"do": "issue_835_land", "next": {"done": "DONE", "ci": "WAITING-CI"}}
    nodes["review"]["do"] = "issue_835_review"
    flow["end_states"]["AWAIT-HUMAN"] = {
        **settled.STOCK["end_states"]["AWAIT-HUMAN"],
        "resume": {"label_human_approved": "land", "person_comment": "begin", "head_moved": "begin"}}
    path.write_text(json.dumps(flow), encoding="utf-8")
    return bare, checkout, config, ssh, heads


def child(scenario, root, bare, checkout, config, ssh, heads):
    os.environ.update(
        PR_CHAIN_CONFIG=config, PR_CHAIN_TEST_BARE=bare, GIT_SSH_COMMAND=ssh, GIT_TERMINAL_PROMPT="0", KIT_REPO=bench.REPO,
        KIT_CHECKOUT=checkout, KIT_WORK=f"{root}/work", PR_CHAIN_WT_ROOT=f"{root}/worktrees", PR_CHAIN_STATE_DIR=f"{root}/github-state",
        PR_CHAIN_BOARD_CONFIG=f"{root}/work/board-config.json", PYTHONDONTWRITEBYTECODE="1",
    )
    sys.path.insert(0, str(ROOT / "chain"))
    import chain_steps
    did, checks, prs, events = [], {}, {}, []
    gated = set()

    def gate(ctx, _args):
        if ctx.pr != APPROVED or APPROVED in gated:
            return "other"
        gated.add(ctx.pr)
        pc.set_state(ctx.pr, gate_kind="ui", gate_comment=1, gate_at=GATE_AT, gate_head=ctx.head)
        pc.die(ctx.pr, "AWAIT-HUMAN", "screenshots posted")
        return "posted"

    def land(ctx, _args):
        did.append(("land", ctx.pr, ctx.external_entry))
        if scenario == "waits-for-ci" and len(did) == 1:
            pc.set_state(ctx.pr, gate_head=ctx.head, ci_wait="")
            pc.die(ctx.pr, "WAITING-CI", "checks run again before the merge")
            return "ci"
        prs[ctx.pr]["state"] = "MERGED"
        return "done"

    def review(ctx, _args):
        did.append(("review", ctx.pr, ctx.external_entry))
        prs[ctx.pr]["state"] = "MERGED"
        return "done"

    import chain_engine
    import shared_steps
    verify_issue = shared_steps.STEPS["shared_issue_verify"]

    def issue_verify(ctx, args):
        outcome = verify_issue(ctx, args)
        if outcome == "verified":  # it has a place: the build would start here
            did.append(("build", ctx.shared.issue_number, ctx.external_entry))
        return outcome

    shared_steps.STEPS["shared_issue_verify"] = issue_verify
    dispatch_saved = shared_steps.STEPS["shared_resume_dispatch"]

    def dispatch(ctx, args):
        if scenario == "moves-after-the-place" and prs[APPROVED]["labels"]:  # a push lands between the place and the landing
            prs[APPROVED]["headRefOid"] = heads[f"{APPROVED} moved"]
            ctx.info = None
        return dispatch_saved(ctx, args)

    shared_steps.STEPS["shared_resume_dispatch"] = chain_engine.STEPS["shared_resume_dispatch"] = dispatch
    for name, step in {"gate": gate, "land": land, "review": review}.items():
        chain_steps.STEPS[f"issue_835_{name}"] = chain_engine.STEPS[f"issue_835_{name}"] = step
    loader = importlib.machinery.SourceFileLoader("issue835_chain", str(ROOT / "bin" / "pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)

    for number in (APPROVED, HOLDER):
        prs[number] = {
            "number": number, "title": f"fixture {number}", "body": "", "state": "OPEN", "isDraft": False, "labels": [], "files": [],
            "url": f"https://github.com/{bench.REPO}/pull/{number}", "author": {"login": "controller"}, "additions": 1, "deletions": 0,
            "headRefName": f"topic/{number}", "headRefOid": heads[f"{number} first"], "baseRefName": "main", "reviewDecision": "",
            "closingIssuesReferences": [], "mergeStateStatus": "CLEAN", "isCrossRepository": False,
        }
        checks[number] = ""  # still running
    issues = []

    class Client:
        def prs(self, **_kwargs):
            return [dict(row) for row in prs.values() if row["state"] == "OPEN"]

        def pr(self, number, **_kwargs):
            return dict(prs[number])

        def issues(self, **_kwargs):
            return [dict(row) for row in issues]

        def issue(self, number, **_kwargs):
            return next(dict(row) for row in issues if row["number"] == number)

        def issue_dependency_counts(self, **_kwargs):
            return {row["number"]: 0 for row in issues}

    def pr_checks(number):
        done = checks[number]
        return {**prs[number], "statusCheckRollup": [
            {"__typename": "CheckRun", "name": name, "status": "COMPLETED" if done else "IN_PROGRESS", "conclusion": done}
            for name in pc.kit.CHECKS]}

    client = Client()
    pc.gh_client = lambda: client
    pc.list_prs = client.prs
    pc.pr_info = lambda number, *, fresh=False: dict(prs[number])
    pc.pr_checks = pr_checks
    pc.gh_events = lambda path: list(events) if path.endswith(f"issues/{APPROVED}/events") else []

    def issue_projection(*args):
        number = int(args[1].rsplit("/", 1)[-1])
        updated_at = max((event["created_at"] for event in events), default=GATE_AT)
        return {"updated_at": updated_at, "labels": list(prs[number]["labels"])}

    pc.gh_json = issue_projection
    pc.branch_head = lambda info: info["headRefOid"]
    pc.pr_state = lambda number: prs[number]["state"]
    pc.chain_label = lambda *_args, **_kwargs: None
    pc.shared_validate_runner = lambda: None
    pc.LIM["head_min_age_minutes"] = 0
    shared_steps._visibility = lambda *_args, **_kwargs: None
    pc.set_shared_operation_scope("issue-835")

    def command(*args):
        sys.argv = [str(ROOT / "bin" / "pr-chain"), *args]
        pc.main()

    def auto():
        command("auto", "--land", "--no-post")

    def status(number):
        return json.loads(pc.state_path(number).read_text(encoding="utf-8"))["status"]

    def label(at):
        prs[APPROVED]["labels"] = [{"name": pc.HUMAN_LABEL}]
        events.append({"event": "labeled", "label": {"name": pc.HUMAN_LABEL}, "actor": {"login": "controller"}, "created_at": at})

    command("run", str(APPROVED), "--no-post")
    command("run", str(HOLDER), "--no-post")
    assert (status(APPROVED), status(HOLDER)) == ("AWAIT-HUMAN", "WAITING-CI"), (status(APPROVED), status(HOLDER))
    issues.append({
        "number": ISSUE, "title": "new work", "body": "", "labels": [{"name": "status/ready-for-agent"}, {"name": "priority/p0"}],
        "assignees": [], "updatedAt": EARLIER, "createdAt": EARLIER, "state": "OPEN", "author": {"login": "controller"}})
    auto()
    assert did == [], f"the only place is taken: {did}"

    if scenario == "resume":
        label(LABELED_AT)
        command("resume")
        assert did == [("land", APPROVED, "resume")], did
        auto()
        assert did == [("land", APPROVED, "resume")], f"the new issue still has no place: {did}"
    elif scenario == "free-thread":
        label(LABELED_AT)
        auto()
        assert did == [("land", APPROVED, "auto")], did
        auto()
        assert did == [("land", APPROVED, "auto")], f"the new issue still has no place: {did}"
        checks[HOLDER] = "SUCCESS"
        command("resume")  # marks the finished checks
        auto()
        auto()
        assert did[1:] == [("review", HOLDER, "auto"), ("build", ISSUE, "auto")], f"with a free place the rest follows: {did}"
    elif scenario == "no-local-save":
        pc.state_path(APPROVED).unlink()  # another computer posted the screenshots; only the shared claim knows it
        label(LABELED_AT)
        auto()
        assert did == [("land", APPROVED, "auto")], did
    elif scenario == "refused-elsewhere":
        pc.state_path(APPROVED).unlink()
        label(LABELED_AT)
        landing, shared_steps._approved_landing = shared_steps._approved_landing, lambda *_args: False
        auto()  # its approval could not be read at the check for a place: refused like any other
        assert did == [], did
        shared_steps._approved_landing = landing
        assert not pc.state_path(APPROVED).exists()
        auto()
        assert did == [("land", APPROVED, "auto")], f"it comes before the new issue again: {did}"
    elif scenario == "finished-checks-elsewhere":
        pc.state_path(HOLDER).unlink()  # another computer parked it, and its checks are done now
        checks[HOLDER] = "SUCCESS"
        auto()
        assert did == [("review", HOLDER, "auto")], f"it comes before the new issue too (#772): {did}"
    elif scenario == "waits-for-ci":
        label(LABELED_AT)
        command("resume")
        assert (did, status(APPROVED)) == ([("land", APPROVED, "resume")], "WAITING-CI"), (did, status(APPROVED))
        checks[APPROVED] = "SUCCESS"
        command("resume")
        assert did == [("land", APPROVED, "resume")] * 2, f"the landing keeps its right to go on: {did}"
    elif scenario == "not-approved":
        auto()
        command("resume")
        assert (did, status(APPROVED)) == ([], "AWAIT-HUMAN"), (did, status(APPROVED))
        label(EARLIER)  # older than the screenshots: no approval of them
        auto()
        command("resume")
        assert (did, status(APPROVED)) == ([], "AWAIT-HUMAN"), (did, status(APPROVED))
    elif scenario == "moved-head":
        label(LABELED_AT)
        prs[APPROVED]["headRefOid"] = heads[f"{APPROVED} moved"]  # the approval was for the first head
        checks[APPROVED] = "SUCCESS"
        auto()
        command("resume")
        assert did == [], f"a new review needs a place like any other: {did}"
        prs[HOLDER]["state"] = "CLOSED"  # frees the only place
        auto()
        assert did == [("review", APPROVED, "auto")], f"it comes before the new issue: {did}"
    elif scenario == "last-save-lost":
        label(LABELED_AT)
        landing, shared_steps._approved_landing = shared_steps._approved_landing, lambda *_args: False
        auto()  # refused for lack of a place: nobody holds its claim now
        shared_steps._approved_landing = landing
        assert did == [], did
        prs[HOLDER]["state"] = "CLOSED"  # there is a free place
        first = heads[f"{APPROVED} first"]
        pc.set_state(APPROVED, status="READY", head=first, gate_kind=None, gate_at=None)
        issue = issues.pop()
        auto()
        assert did == [], f"nothing shows that its landing had begun: an approval may be missing: {did}"
        pc.set_state(APPROVED, gate_head=first, reviewer="review, audit")  # it was landing; only the last save is lost
        issues.append(issue)
        command("auto", "--no-post")
        assert not [row for row in did if row[1] == APPROVED], f"a job that may not merge leaves it alone: {did}"
        did.clear()
        issues.clear()
        prs[APPROVED]["headRefOid"] = heads[f"{APPROVED} moved"]
        auto()
        assert did == [], f"it was finished for another head: {did}"
        prs[APPROVED]["headRefOid"] = first
        auto()
        assert did == [("land", APPROVED, "auto")], f"no resume pass is needed: {did}"
    elif scenario == "moves-after-the-place":
        label(LABELED_AT)
        checks[APPROVED] = "SUCCESS"
        command("resume")
        command("resume")
        auto()
        assert did == [], f"the place was for the landing, not for a new review: {did}"
        prs[HOLDER]["state"] = "CLOSED"  # frees the only place
        command("resume")  # a retry belongs to the resume pass
        assert did == [("review", APPROVED, "resume")], f"with a place of its own the new head is reviewed: {did}"
    print("SCENARIO PASSED")


def run(name):
    with tempfile.TemporaryDirectory(prefix="issue-835-") as folder:
        root = Path(folder)
        bare, checkout, config, ssh, heads = prepare(root)
        env = {**os.environ, "HOME": str(root / "home")}
        (root / "home").mkdir()
        return subprocess.run(
            [sys.executable, "-B", __file__, "--child", name, *map(str, (root, bare, checkout, config, ssh)), json.dumps(heads)],
            cwd=ROOT, env=env, text=True, capture_output=True, timeout=600, check=False)


class ApprovedPlace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Each scenario has its own repository, so all of them run at the same time."""
        with ThreadPoolExecutor() as pool:
            jobs = {name: pool.submit(run, name) for name in SCENARIOS}
        cls.results = {name: job.result() for name, job in jobs.items()}

    def passed(self, name):
        result = self.results[name]
        self.assertIn("SCENARIO PASSED", result.stdout, result.stdout[-3000:] + "\n" + result.stderr[-3000:])

    def test_resume_lands_it_with_every_place_taken(self):
        self.passed("resume")

    def test_a_free_thread_lands_it_before_a_new_issue(self):
        self.passed("free-thread")

    def test_a_free_thread_on_a_computer_without_a_local_save_lands_it(self):
        self.passed("no-local-save")

    def test_one_that_was_refused_once_keeps_its_turn_without_a_local_save(self):
        self.passed("refused-elsewhere")

    def test_finished_checks_seen_only_in_the_shared_claim_come_before_a_new_issue(self):
        self.passed("finished-checks-elsewhere")

    def test_a_landing_that_waited_for_checks_goes_on(self):
        self.passed("waits-for-ci")

    def test_without_an_approval_after_the_screenshots_nothing_starts(self):
        self.passed("not-approved")

    def test_a_new_head_needs_a_place_and_comes_before_a_new_issue(self):
        self.passed("moved-head")

    def test_a_free_thread_lands_one_whose_last_save_was_lost(self):
        self.passed("last-save-lost")

    def test_a_head_that_moves_after_the_extra_place_is_not_reviewed_in_it(self):
        self.passed("moves-after-the-place")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:8], json.loads(sys.argv[8]))
    else:
        unittest.main()
