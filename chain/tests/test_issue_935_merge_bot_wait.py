#!/usr/bin/env python3
"""Issue #935: a landing gives a merge bot its turn only where the settings say that there is one.

land_pr.py runs under a virtual clock with a fake gh: a sleep of its own only moves the clock, so the waited seconds can be
read at the end. Scratch folder, no network."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))

import config  # noqa: E402

HEAD = "a" * 40
# Only land_pr.py's own sleeps are virtual: subprocess's busy wait while it reaps a gh child sleeps for real.
CLOCK = """
import os, runpy, sys, time
now, real_sleep, land = [1_800_000_000.0], time.sleep, os.path.realpath(sys.argv[1])
def sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) != land:
        return real_sleep(seconds)
    now[0] += seconds
    open(os.environ["FAKE_GH"] + "/slept", "a").write(f"{seconds}\\n")
time.time, time.sleep = lambda: now[0], sleep
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
# The pull request is ready to merge as soon as it is approved. BOT_AT: the waited seconds after which a bot merges it.
# TURNS: what the reading right after the first ready one finds, "red", "dismissed" or "behind"; "late-review": GitHub
# counts the approval 20 seconds later than it reports the merge state; "rerun-passes" and "rerun-fails": a draft with an
# old passing readiness result, whose new run becomes visible 20 seconds after the pull request is ready.
FAKE_GH = "#!" + sys.executable + r'''
import json, os, sys
d, a = os.environ["FAKE_GH"], sys.argv[1:]
has = lambda name: os.path.exists(d + "/" + name)
slept = sum(float(x) for x in open(d + "/slept")) if has("slept") else 0
if a[:2] == ["auth", "token"]:
    print("token")
elif a[0] == "api" and "/rules/branches/" in a[1]:
    print(json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci/tests"}]}}]))
elif a[0] == "api" and "/protection/required_status_checks" in a[1]:
    print(json.dumps({"contexts": [], "checks": []}))
elif a[0] == "api" and "/timeline?per_page=100" in a[1]:
    if has("ready"):
        print("2 2026-12-26T11:00:00Z")
elif a[0] == "api" and "check-runs?check_name=dod/ready-for-review" in a[1]:
    runs = [{"id": 1, "started_at": "2026-12-26T10:00:00Z", "conclusion": "success"}]
    if has("ready") and slept >= 20:
        runs.append({"id": 2, "started_at": "2026-12-26T12:00:00Z",
                     "conclusion": "failure" if os.environ["TURNS"] == "rerun-fails" else "success"})
    print(json.dumps({"check_runs": runs}))
elif a[:2] == ["pr", "ready"]:
    open(d + "/ready", "w").close()
elif a[:2] == ["pr", "view"]:
    draft = os.environ["TURNS"].startswith("rerun") and not has("ready")
    pr = {"state": "OPEN", "isDraft": draft, "author": {"login": "owner"}, "headRefOid": "a" * 40, "baseRefOid": "b" * 40,
          "baseRefName": "main", "mergeStateStatus": "BLOCKED", "reviewDecision": "REVIEW_REQUIRED", "mergedBy": None,
          "mergeCommit": None, "statusCheckRollup": [{"name": "ci/tests", "conclusion": "SUCCESS"}]}
    if has("approved"):
        pr.update(mergeStateStatus="CLEAN", reviewDecision="APPROVED")
        if os.environ["TURNS"] == "late-review" and slept < 20:
            pr["reviewDecision"] = "REVIEW_REQUIRED"
        if has("seen"):
            turn = os.environ["TURNS"]
            if turn == "red":
                pr["statusCheckRollup"][0]["conclusion"] = "FAILURE"
            elif turn == "dismissed":
                pr["reviewDecision"] = "REVIEW_REQUIRED"
            elif turn == "behind":
                pr["mergeStateStatus"] = "BEHIND"
        open(d + "/seen", "w").close()
    bot = os.environ["BOT_AT"]
    who = "owner" if has("merged") else "bot" if bot and slept >= float(bot) else ""
    if who:
        pr.update(state="MERGED", mergeStateStatus="UNKNOWN", mergedBy={"login": who}, mergeCommit={"oid": "e" * 40})
    print(json.dumps(pr))
elif a[:2] == ["pr", "review"] or a[0] == "api" and "POST" in a and any(x.endswith("/reviews") for x in a):
    open(d + "/approved", "w").close()
    print("{}")
elif a[:2] == ["pr", "merge"]:
    open(d + "/merged", "w").close()
'''


class MergeBotWait(unittest.TestCase):
    def land(self, wait=None, bot_at="", turns=""):
        folder = pathlib.Path(tempfile.mkdtemp(prefix="issue-935--prc"))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "gh").write_text(FAKE_GH)
        (folder / "gh").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
        env.update(PATH=f"{folder}{os.pathsep}{os.environ['PATH']}", FAKE_GH=str(folder), HOME=str(folder), BOT_AT=bot_at,
                   TURNS=turns, KIT_REPO="owner/name", KIT_MERGER="reviewer", KIT_CHECKS="ci/tests", KIT_WORK=str(folder / "work"))
        if wait is not None:
            env["KIT_MERGE_BOT_WAIT"] = wait
        proc = subprocess.run(
            [sys.executable, "-B", "-c", CLOCK, str(ROOT / "agent-kit/land/land_pr.py"), "1", HEAD, "reviewer", HEAD, "review"],
            capture_output=True, text=True, env=env, timeout=120, check=False)  # catches a hang only
        slept = folder / "slept"
        return (proc.returncode, proc.stdout + proc.stderr, (folder / "merged").exists(),
                sum(float(x) for x in slept.read_text().split()) if slept.exists() else 0)

    def test_without_a_bot_a_ready_pull_request_merges_at_once(self):
        code, out, merged, slept = self.land()
        self.assertEqual((code, merged), (0, True), out)
        self.assertLessEqual(slept, 3, out)  # the pause after the merge itself
        self.assertNotIn("merge bot", out)

    def test_a_bot_gets_the_turn_that_the_settings_give_it(self):
        code, out, merged, slept = self.land(wait="240", bot_at="30")
        self.assertEqual((code, merged), (0, False), out)
        self.assertIn(f"#1 MERGED by bot merge commit {'e' * 40}", out)
        self.assertLessEqual(slept, 45, out)

    def test_a_short_bot_wait_is_not_rounded_up_to_the_poll_interval(self):
        code, out, merged, slept = self.land(wait="1")
        self.assertEqual((code, merged), (0, True), out)
        self.assertLessEqual(slept, 4, out)  # the one-second bot turn plus post-merge confirmation

    def test_after_the_turn_of_the_bot_the_landing_merges(self):
        code, out, merged, slept = self.land(wait="240")
        self.assertEqual((code, merged), (0, True), out)
        self.assertGreaterEqual(slept, 240, out)
        self.assertIn("the merge bot did not merge within 4 min; merging directly", out)

    def test_without_a_bot_the_last_reading_still_stops_the_merge(self):
        for turns, reason in (("red", "required checks not green"), ("dismissed", "no longer ready to merge"), ("behind", "is BEHIND")):
            with self.subTest(turns):
                code, out, merged, _ = self.land(turns=turns)
                self.assertNotEqual(code, 0, out)
                self.assertFalse(merged, out)
                self.assertIn(reason, out)

    def test_an_approval_that_github_counts_late_still_lands(self):
        code, out, merged, slept = self.land(turns="late-review")
        self.assertEqual((code, merged), (0, True), out)
        self.assertLessEqual(slept, 60, out)

    def test_a_draft_waits_for_its_new_readiness_result(self):
        code, out, merged, slept = self.land(turns="rerun-passes")
        self.assertEqual((code, merged), (0, True), out)
        self.assertGreaterEqual(slept, 20, out)
        self.assertLessEqual(slept, 60, out)

    def test_an_old_readiness_result_does_not_merge_a_draft(self):
        code, out, merged, _ = self.land(turns="rerun-fails")
        self.assertNotEqual(code, 0, out)
        self.assertFalse(merged, out)
        self.assertIn("dod/ready-for-review", out)


class Setting(unittest.TestCase):
    def read(self, **land):
        cfg = config.Cfg()
        cfg.load({"land": land}, env={}, near=config.UNSET, fallback=config.UNSET, folder=config.UNSET)
        return cfg

    def test_the_default_is_no_wait(self):
        self.assertEqual(self.read().merge_bot_wait_seconds, 0)

    def test_the_landing_script_gets_the_value(self):
        with mock.patch.object(config, "CFG", self.read(merge_bot_wait_seconds=240)), mock.patch.dict(os.environ, clear=True):
            config.kit_env_defaults()
            self.assertEqual(float(os.environ["KIT_MERGE_BOT_WAIT"]), 240)

    def test_a_value_out_of_range_is_refused(self):
        for value in (-1, 901, "240", True, float("nan")):
            with self.subTest(value), self.assertRaisesRegex(SystemExit, r"\[land\] merge_bot_wait_seconds"):
                self.read(merge_bot_wait_seconds=value)


if __name__ == "__main__":
    unittest.main()
