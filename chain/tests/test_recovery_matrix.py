"""Every end state in chain/flow.json has a recovery proof, an exit reason, or a filed gap.

The states are read from flow.json, so a new end state fails this file until it gets a row. A recovery row names the
existing test that reaches the state and the test that shows the chain taking the work up again; the E2E rows go on to the merge. A name is a def or class in
that file (checked with ast). "text:" means the string must appear in the file, used for scenario labels.
"""
import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "chain" / "tests"
FLOW = json.loads((ROOT / "chain" / "flow.json").read_text(encoding="utf-8"))
END_STATES = FLOW["end_states"]
FAMILY = "test_recovery_retry_family.py"
E2E = "test_recovery_e2e.py"  # the real program, twice: one run stops, a later run finishes the pull request

# state -> (reach, recover): the test that makes the state happen, and the test that proves the chain continues.
RECOVERY = {
    "WAITING-CI": ((E2E, "test_waiting_ci_continues_on_a_later_run"), (E2E, "test_waiting_ci_continues_on_a_later_run")),
    "RESTING": ((E2E, "test_resting_continues_after_the_rest_clears"), (E2E, "test_resting_continues_after_the_rest_clears")),
    "ERROR": (("test_issue_250_transient.py", "scenario_transient"),
              ("test_issue_353_limit_never_parks.py", "scenario_doctor_gives_a_retry_back")),
    "NO-VERDICT": (("test_drift.py", "text:I missing verdict still stops as NO-VERDICT"),
                   ("test_shared_checkpoint.py", "test_no_prior_checkpoint_parks_no_verdict_at_clean_head_and_restores_on_another_host")),
    "UI-NO-VERDICT": (("test_ui_loop.py", "text:F UI review gives no verdict after a fix"), (FAMILY, "test_each_retryable_end_state_wakes_until_cap_then_parks")),
    "MAIN-MOVING": (("test_scenarios.py", "text:drift_tries 1, main always moving: MAIN-MOVING after one fold"),
                    (FAMILY, "test_each_retryable_end_state_wakes_until_cap_then_parks")),
    "FETCH-FAILED": (("test_scenarios.py", "text:review: the PR head is not in the clone: FETCH-FAILED, not marked reviewed"),
                     (FAMILY, "test_each_retryable_end_state_wakes_until_cap_then_parks")),
    "CI-RED": (("test_scenarios.py", "text:CI red"), (FAMILY, "test_each_retryable_end_state_wakes_until_cap_then_parks")),
    "CI-TIMEOUT": (("test_scenarios.py", "text:CI timeout (replay)"), (FAMILY, "test_each_retryable_end_state_wakes_until_cap_then_parks")),
    "STACK-DOWN": (("test_scenarios.py", "text:ui_review maps STACK-BROKEN to STACK-DOWN"),
                   ("test_issue_547_shared_retries.py", "test_stack_down_without_ui_stack_does_not_auto_retry")),
    "RECOVERY-RETRY": ((E2E, "test_recovery_retry_continues_once_the_claim_is_answered"), (E2E, "test_recovery_retry_continues_once_the_claim_is_answered")),
    "LAND-STOPPED": ((E2E, "test_land_stopped_continues_on_a_later_run"), (E2E, "test_land_stopped_continues_on_a_later_run")),
    "BATCH-READY": (("test_batch_land.py", "park_batch_ready"),
                    ("test_issue_464_resume.py", "test_eligible_batch_ready_resumes_through_the_chain_with_its_approval")),
    "NEEDS-PERSON": (("test_scenarios.py", "text:STUCK lifted twice already: the next STUCK cycle ends NEEDS-PERSON"),
                     ("test_issue_640_release_restart.py", "test_label_park_restarts_when_a_person_removes_the_label")),
}

# state -> (reach, why it ends here, proof that a later run leaves it alone or None)
EXIT = {
    "MERGED": (("test_batch_land.py", "text:green: both PRs end MERGED"), "landed on main; nothing is left to resume",
               ("test_issue_426_shared_resume_merged.py", "test_merged_and_closed_prs_end_and_open_ones_resume")),
    "CLOSED": (("test_batch_land.py", "text:a closed PR ends CLOSED and closes the batch"),
               "closed without merge; the batch closes with it",
               ("test_issue_426_shared_resume_merged.py", "test_merged_and_closed_prs_end_and_open_ones_resume")),
    "NOT-OURS": (("test_scenarios.py", "text:outside contributor PR"), "author is not a configured chain author; never touched", None),
    "DRY": (("test_issue_464_resume.py", "test_dry_run_neither_rewrites_nor_resumes_a_stale_local_batch_ready"),
            "dry run writes nothing, so there is nothing to recover", None),
}

# state -> issue number: the recovery proof is missing and the gap is filed.
GAPS = {"READY": 634, "STOPPED": 635, "BUILD-FAILED": 636, "CI-HEAD-MOVED": 639,
        "STUCK": 576, "POLICY-HOLD": 664, "AWAIT-HUMAN": 665}

# flow.json marks these unused; the matrix checks that no node routes to them.
UNUSED = {"HOLD-UI": "flow.json marks it unused"}


def _defined_names(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _unresolved(ref):
    file, name = ref
    path = TESTS / file
    if not (file.startswith("test_") and file.endswith(".py")):
        return f"{file}: not a test_*.py file, so CI would not run it"
    if not path.is_file():
        return f"{file}: no such file"
    if name.startswith("text:"):
        return None if name[len("text:"):] in path.read_text(encoding="utf-8") else f"{file}: text not found: {name[5:]}"
    return None if name in _defined_names(path) else f"{file}: no def or class named {name}"


class RecoveryMatrix(unittest.TestCase):
    def test_error_has_a_real_program_recovery_proof(self):
        reach, recover = RECOVERY["ERROR"]
        self.assertEqual(reach[0], E2E, "ERROR needs a real-program reach case")
        self.assertEqual(recover[0], E2E, "ERROR needs a real-program recovery case")

    def test_every_end_state_has_exactly_one_row(self):
        rows = [set(RECOVERY), set(EXIT), set(GAPS), set(UNUSED)]
        for i, first in enumerate(rows):
            for second in rows[i + 1:]:
                self.assertFalse(first & second, f"state listed twice: {sorted(first & second)}")
        listed = set().union(*rows)
        self.assertEqual(sorted(set(END_STATES) - listed), [], "end states in flow.json with no row in this matrix")
        self.assertEqual(sorted(listed - set(END_STATES)), [], "rows for states flow.json no longer has")

    def test_every_reference_resolves_to_a_test_that_ci_runs(self):
        problems = []
        for state, (reach, recover) in RECOVERY.items():
            problems += [f"{state} reach: {p}" for p in [_unresolved(reach)] if p]
            problems += [f"{state} recover: {p}" for p in [_unresolved(recover)] if p]
        for state, (reach, _why, proof) in EXIT.items():
            problems += [f"{state} reach: {p}" for p in [_unresolved(reach)] if p]
            if proof and _unresolved(proof):
                problems.append(f"{state} leave-alone: {_unresolved(proof)}")
        self.assertEqual(problems, [])

    def test_gaps_name_a_filed_issue(self):
        for state, issue in GAPS.items():
            self.assertIsInstance(issue, int, state)
            self.assertGreater(issue, 0, state)

    def test_unused_states_are_not_routed_to(self):
        routed = {target for node in FLOW["nodes"].values() for target in (node.get("next") or {}).values()}
        for state in UNUSED:
            self.assertTrue(END_STATES[state].get("unused"), f"{state} is in UNUSED but flow.json does not mark it unused")
            self.assertNotIn(state, routed)


if __name__ == "__main__":
    unittest.main()
