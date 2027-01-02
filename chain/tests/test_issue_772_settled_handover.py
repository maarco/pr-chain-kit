"""#772: resume leaves a pull request whose checks have finished to the next free thread, and runs no review itself.

Every step is the real `pr-chain` command on a real shared claim: the program parks the pull request, marks it and takes it.
Only GitHub and the review itself are stand-ins.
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

import test_shared_transport_cli as bench
from template_config import TEMPLATE

ROOT = Path(__file__).resolve().parents[2]
STOCK = json.loads((TEMPLATE / "workflow.json").read_text(encoding="utf-8"))
NUMBERS = (81, 82)


def prepare(root, threads):
    """The bench's repository with two pull requests, and a workflow that ends at the first review."""
    bare, checkout, config, ssh, _base, _branch, _head = bench.fixture(root, "single")
    heads = {}
    for number in NUMBERS:
        bench.git(checkout, "switch", "--quiet", "-c", f"topic/{number}", "main")
        for name in ("first", "moved"):
            (checkout / f"{number}.txt").write_text(name, encoding="utf-8")
            bench.git(checkout, "add", f"{number}.txt")
            bench.git(checkout, "commit", "--quiet", "-m", f"test: {name} head of {number}")
            heads[f"{number} {name}"] = bench.git(checkout, "rev-parse", "HEAD")
        bench.git(checkout, "push", "--quiet", str(bare), f"HEAD:refs/heads/topic/{number}", f"HEAD:refs/pull/{number}/head")
        bench.git(checkout, "switch", "--quiet", "main")
    path = config.parent / "workflow.json"
    flow = json.loads(path.read_text(encoding="utf-8"))
    flow["nodes"].pop("publish")
    flow["nodes"]["reconcile"]["next"]["pr_ready"] = "dispatch"
    flow["nodes"].update(
        dispatch={"do": "shared_resume_dispatch", "next": {
            "new_pr": "begin", "resume_stop_check": "begin", "resume_land_audit": "ERROR", "resume_land_try": "ERROR",
            "resume_seed_check": "ERROR", "unknown": "RECOVERY-RETRY"}},
        begin={"do": "start_run", "next": {"ok": "checks"}},
        checks={"do": "ci_pending_review", "next": {"pending": "WAITING-CI", "settled": "review"}},
        review={"do": "issue_772_review", "next": {"done": "DONE"}},
    )
    flow["end_states"]["WAITING-CI"] = {**STOCK["end_states"]["WAITING-CI"], "resume": {"ci_done_before_review": "begin"}}
    path.write_text(json.dumps(flow), encoding="utf-8")
    (root / "work").mkdir(exist_ok=True)
    (root / "work" / "board-config.json").write_text(json.dumps({"threads": threads}), encoding="utf-8")
    return bare, checkout, config, ssh, heads


def child(scenario, root, bare, checkout, config, ssh, heads):
    os.environ.update(
        PR_CHAIN_CONFIG=config, PR_CHAIN_TEST_BARE=bare, GIT_SSH_COMMAND=ssh, GIT_TERMINAL_PROMPT="0", KIT_REPO=bench.REPO,
        KIT_CHECKOUT=checkout, KIT_WORK=f"{root}/work", PR_CHAIN_WT_ROOT=f"{root}/worktrees", PR_CHAIN_STATE_DIR=f"{root}/github-state",
        PR_CHAIN_BOARD_CONFIG=f"{root}/work/board-config.json", PYTHONDONTWRITEBYTECODE="1",
    )
    sys.path.insert(0, str(ROOT / "chain"))
    import chain_steps
    reviews, checks, prs = [], {}, {}

    def review(ctx, _args):
        reviews.append((ctx.pr, ctx.external_entry))
        prs[ctx.pr]["state"] = "MERGED"
        return "done"

    chain_steps.STEPS["issue_772_review"] = review
    import chain_engine
    chain_engine.STEPS["issue_772_review"] = review
    loader = importlib.machinery.SourceFileLoader("issue772_chain", str(ROOT / "bin" / "pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    import shared_steps

    for number in NUMBERS:
        prs[number] = {
            "number": number, "title": f"fixture {number}", "body": "", "state": "OPEN", "isDraft": False, "labels": [], "files": [],
            "url": f"https://github.com/{bench.REPO}/pull/{number}", "author": {"login": "controller"}, "additions": 1, "deletions": 0,
            "headRefName": f"topic/{number}", "headRefOid": heads[f"{number} first"], "baseRefName": "main", "reviewDecision": "",
            "closingIssuesReferences": [], "mergeStateStatus": "CLEAN", "isCrossRepository": False,
        }
        checks[number] = ""  # still running

    class Client:
        def prs(self, **_kwargs):
            return [dict(row) for row in prs.values() if row["state"] == "OPEN"]

        def issues(self, **_kwargs):
            return []

    looks = []

    def pr_checks(number):
        looks.append(number)
        done = checks[number]
        return {**prs[number], "statusCheckRollup": [
            {"__typename": "CheckRun", "name": name, "status": "COMPLETED" if done else "IN_PROGRESS", "conclusion": done}
            for name in pc.kit.CHECKS]}

    client = Client()
    pc.gh_client = lambda: client
    pc.list_prs = client.prs
    pc.pr_info = lambda number, *, fresh=False: dict(prs[number])
    pc.pr_checks = pr_checks
    pc.branch_head = lambda info: info["headRefOid"]
    pc.pr_state = lambda number: prs[number]["state"]
    pc.chain_label = lambda *_args, **_kwargs: None
    pc.shared_validate_runner = lambda: None
    pc.LIM["head_min_age_minutes"] = 0
    shared_steps._visibility = lambda *_args, **_kwargs: None
    pc.set_shared_operation_scope("issue-772")

    def command(*args):
        sys.argv = [str(ROOT / "bin" / "pr-chain"), *args]
        pc.main()

    def saved(number):
        return json.loads(pc.state_path(number).read_text(encoding="utf-8"))

    for number in NUMBERS:
        command("run", str(number), "--no-post")
        assert (saved(number)["status"], saved(number)["ci_wait"]) == ("WAITING-CI", "review"), saved(number)
    assert reviews == [], reviews

    if scenario == "handover":
        command("resume")
        command("auto", "--land", "--no-post")
        assert reviews == [], f"checks still run: {reviews}"
        checks.update({81: "SUCCESS", 82: "FAILURE"})  # a red check has finished too: the fixer has to get it
        looks.clear()
        command("resume")
        assert reviews == [], f"resume ran a review itself: {reviews}"
        assert sorted(looks) == [81, 82], f"one look for each pull request: {looks}"
        assert [saved(n)["ci_settled"] for n in NUMBERS] == [heads["81 first"], heads["82 first"]], [saved(n) for n in NUMBERS]
        checks[81] = ""  # required checks can rerun at the same head after the handover
        command("resume")
        assert saved(81)["ci_settled"] is False, f"same-head rerun kept the settled mark: {saved(81)}"
        checks[81] = "SUCCESS"
        command("resume")
        assert saved(81)["ci_settled"] == heads["81 first"], f"finished checks did not restore the handover: {saved(81)}"
        command("auto", "--land", "--no-post")
        assert reviews == [(81, "auto")], reviews
        command("auto", "--land", "--no-post")
        assert reviews == [(81, "auto"), (82, "auto")], reviews
    elif scenario == "withdrawn":
        checks.update({81: "SUCCESS", 82: "SUCCESS"})
        command("resume")
        prs[81]["headRefOid"] = heads["81 moved"]  # a new head
        checks.update({81: "", 82: ""})  # and checks that run again at the same one
        command("auto", "--land", "--no-post")
        assert reviews == [], f"the mark holds for one head and only while its checks are done: {reviews}"
        checks.update({81: "SUCCESS", 82: "SUCCESS"})
        command("resume")
        assert reviews == [] and saved(81)["ci_settled"] == heads["81 moved"], (reviews, saved(81))
        command("auto", "--land", "--no-post")
        command("auto", "--land", "--no-post")
        assert sorted(reviews) == [(81, "auto"), (82, "auto")], reviews
    elif scenario == "other-host":
        pc.state_path(81).unlink()  # this host never saw the pull request; only the shared claim knows it
        checks[81] = "SUCCESS"
        command("resume")
        assert reviews == [] and saved(81)["ci_settled"] == heads["81 first"], (reviews, saved(81))
        command("auto", "--land", "--no-post")
        assert reviews == [(81, "auto")], reviews
    elif scenario == "auto-without-local-state":
        checks.update({81: "SUCCESS", 82: "SUCCESS"})
        command("resume")
        assert [saved(n)["ci_settled"] for n in NUMBERS] == [heads[f"{n} first"] for n in NUMBERS]
        for number in NUMBERS:
            pc.state_path(number).unlink()  # another host has only the shared claim
        command("auto", "--land", "--no-post")
        command("auto", "--land", "--no-post")
        assert sorted(reviews) == [(81, "auto"), (82, "auto")], reviews
    elif scenario == "resume-busy":  # #902: no resume pass gets to these pull requests
        looks.clear()
        command("auto", "--land", "--no-post")
        assert reviews == [] and sorted(looks) == [81, 82], f"checks still run: {reviews}, looks {looks}"
        checks.update({81: "SUCCESS", 82: "FAILURE"})
        looks.clear()
        command("auto", "--land", "--no-post")
        assert reviews == [(81, "auto")], reviews
        assert 82 not in looks, f"it looked further than the first finished one: {looks}"
        command("auto", "--land", "--no-post")
        assert reviews == [(81, "auto"), (82, "auto")], reviews
    elif scenario == "one-thread-auto":  # #902: with one thread the review stays with resume
        looks.clear()
        checks.update({81: "SUCCESS", 82: "SUCCESS"})
        command("auto", "--land", "--no-post")
        assert reviews == [] and looks == [], (reviews, looks)
    elif scenario == "one-thread":
        checks.update({81: "SUCCESS", 82: "SUCCESS"})
        command("resume")
        assert reviews == [(81, "resume"), (82, "resume")], reviews
    print("SCENARIO PASSED")


def run(name, threads=2):
    with tempfile.TemporaryDirectory(prefix="issue-772-") as folder:
        root = Path(folder)
        bare, checkout, config, ssh, heads = prepare(root, threads)
        env = {**os.environ, "HOME": str(root / "home")}
        (root / "home").mkdir()
        return subprocess.run(
            [sys.executable, "-B", __file__, "--child", name, *map(str, (root, bare, checkout, config, ssh)), json.dumps(heads)],
            cwd=ROOT, env=env, text=True, capture_output=True, timeout=600, check=False)


class SettledHandover(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Each scenario has its own repository, so all of them run at the same time."""
        with ThreadPoolExecutor() as pool:
            jobs = {name: pool.submit(run, name) for name in ("handover", "withdrawn", "other-host", "auto-without-local-state")}
            jobs["one-thread"] = pool.submit(run, "one-thread", threads=1)
            jobs["resume-busy"] = pool.submit(run, "resume-busy")
            jobs["one-thread-auto"] = pool.submit(run, "one-thread-auto", threads=1)
        cls.results = {name: job.result() for name, job in jobs.items()}

    def passed(self, name):
        result = self.results[name]
        self.assertIn("SCENARIO PASSED", result.stdout, result.stdout[-3000:] + "\n" + result.stderr[-3000:])

    def test_resume_marks_it_and_a_free_thread_runs_the_review(self):
        self.passed("handover")

    def test_a_new_head_or_checks_that_run_again_take_the_mark_back(self):
        self.passed("withdrawn")

    def test_a_host_without_a_local_save_can_take_it_too(self):
        self.passed("other-host")

    def test_auto_on_a_host_without_local_saves_takes_settled_prs(self):
        self.passed("auto-without-local-state")

    def test_with_one_thread_resume_still_runs_it(self):
        self.passed("one-thread")

    def test_a_free_thread_looks_itself_when_no_resume_pass_does(self):
        self.passed("resume-busy")

    def test_with_one_thread_auto_does_not_take_the_review(self):
        self.passed("one-thread-auto")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:8], json.loads(sys.argv[8]))
    else:
        unittest.main()
