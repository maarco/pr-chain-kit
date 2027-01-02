"""#1034: a pull request that keeps failing review gets the redesign after a number of failed reviews, not only of rests."""
import importlib
import json
import pathlib
import sys
import tempfile
import types
import unittest

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
chain_steps = importlib.import_module("chain_steps")
dependencies = importlib.import_module("dependencies")

PR = 812
FIRST, HEAD = "a" * 40, "b" * 40  # the head at the start of the run, and the one that just failed its review
FAIL = {"pr": PR, "stage": "verdict", "kind": "review", "verdict": "FAIL", "head": HEAD}
AUDIT = {"pr": PR, "stage": "audit", "kind": "gate", "verdict": "FAIL"}
PASS = dict(FAIL, verdict="PASS")
REDESIGN = {"pr": PR, "stage": "redesign", "n": 1, "head": "c" * 40, "note": "pushed"}
FINDING = "- P2 x.py:9 - the next rare case"


class RedesignAfterFails(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="redesign--prc")
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        self.ledger, self.state, self.verdict = self.root / "ledger.jsonl", self.root / "STATE.json", self.root / "verdict.md"
        self.state.write_text("{}")
        self.verdict.write_text(f"FAIL\nFindings:\n{FINDING}\n")
        (self.root / "prs" / str(PR)).mkdir(parents=True)
        self.posted, self.saved, self.fixes = [], {}, []
        self.limit, self.description_only = 8, False

    def context(self, src="rev review", redesigns=0):
        def sh(*command, **_options):
            self.posted.append(" ".join(command))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        def fix(*args, **kwargs):
            self.fixes.append((args[4], args[3].read_text().splitlines()[1], kwargs))
            return None, "fixer said BLOCKED"

        pc = types.SimpleNamespace(
            LEDGER=self.ledger, WORK=self.root, REST_STOP=10, REDESIGN_TRIES=2, REDESIGN_MODEL="strong", DRY=False,
            REPO="o/r", MARK="<!-- ", LIM={"redesign_after_fails": self.limit, "stuck_lifts_max": 2},
            sh=sh, fix=fix, scrub=str, log=lambda text: None, ledger=lambda **row: None, resolve_cmd=str,
            label_flags=lambda names: [f"--label={name}" for name in names],
            finding_key=str, finding_history=lambda pr, limit=15: [FINDING],
            metadata_only_findings=lambda findings: self.description_only,
            set_state=lambda pr, **kw: self.saved.update(kw), state_path=lambda pr: self.state)
        return types.SimpleNamespace(pc=pc, pr=PR, a=types.SimpleNamespace(), rested=1, first_head=FIRST, head=HEAD, src=src,
                                     vp=self.verdict, prev_key=None, st0={"redesigns": redesigns}, why="", prev={})

    def after(self, rows, **kw):
        self.ledger.write_text("".join((row if isinstance(row, str) else json.dumps(row)) + "\n" for row in rows))
        return chain_steps.same_findings(self.context(**kw), {})

    def test_the_eighth_failed_review_or_audit_in_a_row_starts_the_redesign(self):
        self.assertEqual(self.after([FAIL] * 8), "redesign")
        self.assertEqual(self.after([FAIL, dict(AUDIT, stage="verdict")] * 4), "redesign")

    def test_the_seventh_goes_to_the_fixer(self):
        self.assertEqual(self.after([FAIL] * 7), "new")

    def test_a_pass_starts_the_count_again(self):
        self.assertEqual(self.after([FAIL] * 5 + [PASS] + [FAIL] * 3), "new")

    def test_a_pushed_redesign_a_lifted_stop_and_a_release_start_it_again(self):
        for row in (REDESIGN, {"pr": PR, "stage": "stuck-lifted"}, {"pr": PR, "stage": "needs-person-released"}):
            with self.subTest(row["stage"]):
                self.assertEqual(self.after([FAIL] * 8 + [row] + [FAIL] * 2), "new")

    def test_a_redesign_that_did_not_run_or_pushed_nothing_does_not(self):
        for head in (None, "DISPUTE", "FETCH-FAILED"):
            with self.subTest(head=head):
                self.assertEqual(self.after([FAIL] * 8 + [dict(REDESIGN, head=head), FAIL]), "redesign")

    def test_audit_summary_does_not_count_a_failed_audit_twice(self):
        rows = [row for _ in range(4) for row in (dict(AUDIT, stage="verdict"), AUDIT)]
        self.assertEqual(self.after(rows), "new")

    def test_a_body_only_redesign_does_not_reset_the_failure_streak(self):
        rows = [dict(FAIL, head=HEAD) for _ in range(8)]
        rows += [{"pr": PR, "stage": "redesign", "head": HEAD, "pushed": False}, dict(FAIL, head=HEAD)]
        self.assertEqual(self.after(rows), "redesign")

    def test_legacy_body_only_redesign_does_not_reset_the_failure_streak(self):
        rows = [dict(FAIL, head=HEAD) for _ in range(8)]
        rows += [{"pr": PR, "stage": "redesign", "head": HEAD}, dict(FAIL, head=HEAD)]
        self.assertEqual(self.after(rows), "redesign")

    def test_body_only_redesign_is_logged_as_unpushed(self):
        ctx = self.context()
        logged = []
        ctx.pc.ledger = lambda **row: logged.append(row)
        ctx.pc.fix = lambda *_args, **_kwargs: (HEAD, "body-only fix posted")
        self.assertEqual(chain_steps.agent_redesign(ctx, {}), "landed")
        self.assertIs(logged[0].get("pushed"), False)

    def test_after_the_last_redesign_the_pull_request_is_stuck(self):
        self.assertEqual(self.after([FAIL] * 8, redesigns=2), "stuck")

    def test_minus_one_turns_the_count_off(self):
        self.limit = float("inf")  # how the program reads -1
        self.assertEqual(self.after([FAIL] * 30), "new")

    def test_other_pull_requests_and_unreadable_rows_do_not_count(self):
        other = [dict(FAIL, pr=81), dict(FAIL, pr=[PR]), dict(FAIL, verdict=None), "[812]", "{812", "812", ""]
        self.assertEqual(self.after([FAIL] * 7 + other * 8), "new")
        self.assertEqual(self.after([FAIL] * 7 + other + [FAIL]), "redesign")
        self.ledger.write_bytes(b"\xff812\n" + (json.dumps(FAIL) + "\n").encode() * 8)
        self.assertEqual(chain_steps.same_findings(self.context(), {}), "redesign")

    def test_no_run_history_means_no_failed_review(self):
        self.assertEqual(chain_steps.same_findings(self.context(), {}), "new")

    def test_red_tests_a_conflict_and_a_persons_comments_still_go_to_the_fixer(self):
        for src in ("human feedback", "review replaced by a person's comments", "review replaced by red CI",
                    "review replaced by a merge conflict"):
            with self.subTest(src):
                self.assertEqual(self.after([FAIL] * 8, src=src), "new")

    def test_findings_about_the_description_alone_are_not_redesigned(self):
        self.description_only = True
        self.assertEqual(self.after([FAIL] * 8), "new")

    def test_current_description_only_failure_stays_with_fixer_after_code_findings(self):
        self.ledger.write_text((json.dumps(FAIL) + "\n") * 8)
        self.verdict.write_text("FAIL\nFindings:\n- P2 pr.md:4 - stale description\n")
        ctx = self.context()
        ctx.pc.finding_history = lambda pr: [FINDING, "- P2 pr.md:4 - stale description"]
        ctx.pc.metadata_only_findings = dependencies.metadata_only_findings
        self.assertEqual(chain_steps.same_findings(ctx, {}), "new")

    def test_the_redesign_starts_from_the_head_that_failed(self):
        self.ledger.write_text((json.dumps(FAIL) + "\n") * 8)
        ctx = self.context()
        self.assertEqual(chain_steps.same_findings(ctx, {}), "redesign")
        self.assertEqual(chain_steps.agent_redesign(ctx, {}), "failed")
        self.assertEqual(self.fixes, [(HEAD, f"head {HEAD}", {"prompt": "redesign.md"})])

    def test_the_public_texts_name_the_failed_reviews_and_the_head_that_failed(self):
        self.ledger.write_text((json.dumps(FAIL) + "\n") * 9)
        ctx = self.context(redesigns=2)
        self.assertEqual(chain_steps.same_findings(ctx, {}), "stuck")
        chain_steps.stuck_report(ctx, {})
        self.assertEqual(["failed review 9 times in a row" in text for text in self.posted], [True, True], self.posted)
        self.assertIn("failed review 9 times in a row", ctx.why)
        self.assertIn(f"stuck head={HEAD}", self.posted[1])
        self.assertEqual(self.saved["stuck_head"], HEAD)

    def test_stuck_report_parks_when_label_preflight_times_out(self):
        ctx = self.context()
        ctx.repeats = "failed review 9 times"

        def timed_out(_names):
            raise RuntimeError("gh api labels request timed out")

        ctx.pc.label_flags = timed_out
        self.assertEqual(chain_steps.stuck_report(ctx, {}), "done")
        self.assertEqual(len(self.posted), 2, self.posted)
        self.assertIn("gh issue create -R o/r --label bug", self.posted[0])
        self.assertIn("gh pr comment 812 -R o/r", self.posted[1])
        self.assertEqual(self.saved["stuck_head"], HEAD)

    def test_both_shipped_workflows_have_the_limit_and_the_two_ways_out(self):
        for path in ("chain/flow.json", "docs/specs/github-coordination/proposed/workflow.json"):
            with self.subTest(path):
                flow = json.loads((ROOT / path).read_text(encoding="utf-8"))
                self.assertEqual(flow["limits"].get("redesign_after_fails", {}).get("value"), 8)
                self.assertEqual({k: flow["nodes"]["same_findings"]["next"].get(k) for k in ("redesign", "stuck")},
                                 {"redesign": "redesign", "stuck": "stuck_report"})


if __name__ == "__main__":
    unittest.main()
