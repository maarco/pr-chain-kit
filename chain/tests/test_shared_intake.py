"""Shared intake chooses among available resources before starting workers."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github
import issue_branches
import shared_steps
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind


class SharedIntakeTest(unittest.TestCase):
    def test_automatic_picker_scans_issue_pages_beyond_ten(self):
        client = object.__new__(github.Client)
        client.repo = "sample/example"

        def issue_page(path, max_age, project, stale):
            page = int(parse_qs(urlsplit(path).query).get("page", ["1"])[0])
            rows = [{"number": (page - 1) * 100 + offset, "state": "open", "labels": [], "assignees": []}
                    for offset in range(1, 101)]
            link = (f'<https://api.github.com/repos/sample/example/issues?state=open&per_page=100&page={page + 1}>'
                    '; rel="next"' if page < 11 else "")
            return {"body": project(rows), "link": link}

        client._get = issue_page
        self.pc.gh_client = lambda: client

        self.assertEqual(len(shared_steps._open_issues(self.ctx)), 1100)

    def test_automatic_picker_skips_issue_with_open_native_blocker(self):
        self.add_issue(671, "ready")
        self.blockers[671] = [{"number": 42, "state": "OPEN"}]

        self.assertIsNone(shared_steps._choose(self.ctx))

    def test_closed_blockers_pass_but_one_open_blocker_holds(self):
        self.add_issue(20, "ready")
        self.add_issue(21, "ready")
        self.blockers[20] = [{"number": 42, "state": "CLOSED"}]
        self.blockers[21] = [{"number": 42, "state": "CLOSED"}, {"number": 43, "state": "OPEN"}]

        candidates = shared_steps._eligible_issues(self.ctx, self.prs)
        self.assertEqual([issue["number"] for issue in candidates], [20])
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 20)

    def test_automatic_picker_skips_handoff_retry_with_open_native_blocker(self):
        _parked, remote = self.handoff_parked_issue()
        self.add_pr(6, "high", links=[34])
        self.add_issue(34, "ready")
        self.blockers[34] = [{"number": 42, "state": "OPEN"}]

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            selected = shared_steps._choose(self.ctx)

        self.assertFalse(selected and selected.get("number") == 34 and selected.get("handoff_retry"))

    def test_blocked_handoff_retry_keeps_the_repro_mark(self):
        _parked, remote = self.handoff_parked_issue()
        self.add_pr(6, "high", links=[34])
        self.add_issue(34, "ready", "bug", "status/needs-repro")
        self.bodies[34] = "## Root cause\nThe cache key is stale."
        self.blockers[34] = [{"number": 42, "state": "OPEN"}]

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            selected = shared_steps._choose(self.ctx)

        self.assertFalse(selected and selected.get("number") == 34 and selected.get("handoff_retry"))
        self.assertEqual(self.issues[-1]["labels"], ["ready", "bug", "status/needs-repro"])
        self.assertFalse(any("--remove-label" in call for call in self.label_updates), self.label_updates)

    def test_dependency_read_failure_fails_closed_and_logs_retry_reason(self):
        self.add_issue(671, "ready")
        self.blockers[671] = RuntimeError("dependency API unavailable")

        self.assertIsNone(shared_steps._choose(self.ctx))
        self.assertTrue(any("issue #671" in line and "dependency" in line for line in self.logs), self.logs)

    def test_dependency_managed_label_does_not_override_independent_holds(self):
        self.add_issue(671, "managed", "dependency-blocked", "blocked")
        self.blockers[671] = [{"number": 42, "state": "CLOSED"}]

        self.assertIsNone(shared_steps._choose(self.ctx))
        self.assertEqual(self.label_updates, [])

    def test_dependency_blocked_alias_does_not_discard_general_selection_hold(self):
        self.pick["dependency_blocked_label"] = "blocked"
        self.add_issue(671, "managed", "blocked")
        self.blockers[671] = []

        self.assertIsNone(shared_steps._choose(self.ctx))

    def test_dependency_managed_issue_preserves_human_unsupported_and_triage_holds(self):
        for hold in ("manual-hold", "status/ready-for-human", "status/unsupported", "status/needs-approval",
                     "status/needs-triage"):
            with self.subTest(hold=hold):
                self.issues.clear()
                self.label_updates.clear()
                self.pick["blocked_labels"].append(hold)
                self.add_issue(671, "managed", "dependency-blocked", hold)
                self.blockers[671] = [{"number": 42, "state": "CLOSED"}]

                self.assertIsNone(shared_steps._choose(self.ctx))
                self.assertEqual(self.label_updates, [])

    def test_default_workflow_keeps_approval_hold_on_managed_issue(self):
        workflow_path = Path(__file__).resolve().parents[2] / "docs/specs/github-coordination/proposed/workflow.json"
        settings = json.loads(workflow_path.read_text())["nodes"]["shared_pick_issue"]["settings"]
        self.pick.update(settings)
        self.add_issue(671, "status/dependency-managed", "status/blocked-by-dependency", "status/needs-approval")
        self.blockers[671] = []

        self.assertIsNone(shared_steps._choose(self.ctx))

    def test_dependency_managed_issue_is_eligible_when_its_blocker_closes(self):
        self.add_issue(671, "managed", "dependency-blocked")
        self.blockers[671] = [{"number": 42, "state": "CLOSED"}]

        self.assertEqual(shared_steps._choose(self.ctx)["number"], 671)

    def test_dependency_managed_issue_still_respects_assignment_and_claims(self):
        self.add_issue(671, "managed", "dependency-blocked")
        self.issues[0]["assignees"] = [{"login": "person"}]
        self.blockers[671] = []
        self.assertIsNone(shared_steps._choose(self.ctx))

        self.issues[0]["assignees"] = []
        self.occupy(ResourceKind.ISSUE, 671)
        self.assertIsNone(shared_steps._choose(self.ctx))

    def test_unmanaged_blocked_label_stays_a_hold_after_dependency_closes(self):
        self.add_issue(671, "status/blocked")
        self.blockers[671] = [{"number": 42, "state": "CLOSED"}]

        self.assertIsNone(shared_steps._choose(self.ctx))
        self.assertEqual(self.label_updates, [])

    def test_explicit_managed_issue_ignores_only_its_dependency_hold_label(self):
        self.pick["blocked_labels"].append("dependency-blocked")
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {"requested_issue": 671}
        self.ctx.shared.selected = {"kind": "issue", "number": 671, "requested": True}
        self.pc.gh_json = Mock(return_value={
            "number": 671, "title": "managed fixture", "body": "Repro: run it", "state": "OPEN",
            "labels": [{"name": "managed"}, {"name": "dependency-blocked"}], "assignees": [],
        })

        self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "picked")

    def test_claim_rechecks_native_blockers_before_acquiring_issue(self):
        self.ctx.pc.DRY = False
        self.ctx.shared.selected = {"kind": "issue", "number": 671}
        self.blockers[671] = [{"number": 42, "state": "OPEN"}]

        with patch.object(shared_steps, "_acquire", return_value="acquired") as acquire:
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "error")
            acquire.assert_not_called()
        self.assertIn("open native blocker", self.ctx.why)

    def test_handoff_retry_rechecks_native_blockers_before_continuing(self):
        self.add_issue(671, "managed", "dependency-blocked")
        self.blockers[671] = [{"number": 42, "state": "OPEN"}]
        self.ctx.shared.issue_number = 671
        self.ctx.shared.selected = {"kind": "issue", "number": 671, "handoff_retry": True}

        with patch.object(shared_steps, "_verify_handler", return_value="verified"), \
                patch.object(shared_steps, "_release_issue_after_intake_check", return_value="lost") as release:
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "lost")

        release.assert_called_once_with(
            self.ctx, 671, "issue #671 acquired an open native blocker before work started"
        )

    def test_handoff_retry_rechecks_manual_holds_and_assignment(self):
        self.pick["blocked_labels"].append("manual-hold")
        for hold, assignees in (("manual-hold", []), (None, [{"login": "person"}])):
            with self.subTest(hold=hold, assignees=assignees):
                self.issues.clear()
                self.add_issue(671, "managed", "dependency-blocked", *([hold] if hold else []))
                self.issues[0]["assignees"] = assignees
                self.blockers[671] = []
                self.ctx.shared.issue_number = 671
                self.ctx.shared.selected = {"kind": "issue", "number": 671, "handoff_retry": True}

                with patch.object(shared_steps, "_verify_handler", return_value="verified"), \
                        patch.object(shared_steps, "_release_issue_after_intake_check", return_value="lost") as release:
                    self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "lost")

                release.assert_called_once()

    def test_issue_verify_reconciles_managed_readiness_once(self):
        self.ctx.shared.issue_number = 671
        self.add_issue(671, "managed", "dependency-blocked")
        self.blockers[671] = [{"number": 42, "state": "CLOSED"}]

        with patch.object(shared_steps, "_verify_handler", return_value="verified"):
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "verified")
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "verified")
        self.assertEqual(len(self.label_updates), 1)
        self.assertEqual(set(self.issues[0]["labels"]), {"managed", "status/ready-for-agent"})

    def test_managed_marker_without_dependency_blocked_label_does_not_reconcile(self):
        self.ctx.shared.issue_number = 671
        self.add_issue(671, "managed", "ready")
        self.blockers[671] = []

        with patch.object(shared_steps, "_verify_handler", return_value="verified"):
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "verified")

        self.assertEqual(self.label_updates, [])

    def test_handoff_retry_reconciles_managed_readiness_when_blockers_close(self):
        self.ctx.shared.issue_number = 671
        self.ctx.shared.selected = {"kind": "issue", "number": 671, "handoff_retry": True}
        self.add_issue(671, "managed", "dependency-blocked")
        self.blockers[671] = []

        with patch.object(shared_steps, "_verify_handler", return_value="verified"):
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "verified")

        self.assertEqual(set(self.issues[0]["labels"]), {"managed", "status/ready-for-agent"})

    def test_dependency_blocked_alias_does_not_clear_general_verification_hold(self):
        self.pick["dependency_blocked_label"] = "blocked"
        self.ctx.shared.issue_number = 671
        self.add_issue(671, "managed", "blocked")
        self.blockers[671] = []

        with patch.object(shared_steps, "_verify_handler", return_value="verified"), \
                patch.object(shared_steps, "_release_issue_after_intake_check", return_value="lost") as release:
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "lost")

        release.assert_called_once_with(self.ctx, 671, "issue #671 has manual hold label(s): blocked")

    def test_dry_run_does_not_publish_managed_readiness(self):
        self.pc.DRY = True
        self.ctx.shared.issue_number = 671
        self.add_issue(671, "managed", "dependency-blocked")
        self.blockers[671] = []

        with patch.object(shared_steps, "_verify_handler", return_value="verified"):
            self.assertEqual(shared_steps.shared_issue_verify(self.ctx, {}), "verified")
        self.assertEqual(self.label_updates, [])

    def test_failed_issue_wakes_only_with_changed_evidence_and_same_claim(self):
        parked = self.explicit_parked_issue(checkpoint_oid=None)
        parked.record.linked_resources = ()
        self.ctx.external_entry = "auto"
        self.ctx.external_context = {}
        self.ctx.shared.selected = {"kind": "issue", "number": 34}
        self.pc.local_issue_reconsiderable = Mock(return_value=False)
        self.assertEqual(shared_steps._read_candidate_claim(self.ctx, "issue", 34)[0], "unavailable")
        self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, False))
        self.pc.local_issue_reconsiderable.return_value = True
        self.assertEqual(shared_steps._read_candidate_claim(self.ctx, "issue", 34)[0], "ready")
        self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, True))
        self.assertEqual(shared_steps._first_available(self.ctx, "issue", [{"number": 34}]), {"number": 34})
        parked.record.pending_effect = "unresolved"
        self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, False))

    def test_build_error_cooldown_is_shared_and_wakes_automatically(self):
        workflow = json.loads((Path(__file__).resolve().parents[2] / "docs/specs/github-coordination/proposed/workflow.json").read_text())
        self.assertEqual(workflow["end_states"]["BUILD-ERROR"]["group"], "waiting")
        parked = self.explicit_parked_issue(checkpoint_oid=None)
        parked.record.wake_condition = "build-error-until:2000"
        parked.record.linked_resources = ()
        self.ctx.external_entry = "auto"
        self.ctx.external_context = {}
        self.ctx.shared.selected = {"kind": "issue", "number": 34}
        with patch("shared_steps.time.time", return_value=1999):
            self.assertEqual(shared_steps._read_candidate_claim(self.ctx, "issue", 34)[0], "unavailable")
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, False))
            self.assertIsNone(shared_steps._first_available(self.ctx, "issue", [{"number": 34}]))
            self.ctx.shared.issue_snapshot = parked
            self.assertEqual(shared_steps._explicit_issue_pick_outcome(self.ctx, 34, "unavailable"), "unavailable")
            self.assertIn("retry cooldown", self.ctx.why)
        with patch("shared_steps.time.time", return_value=2000):
            self.assertEqual(shared_steps._read_candidate_claim(self.ctx, "issue", 34)[0], "ready")
            self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, True))
            self.assertEqual(shared_steps._first_available(self.ctx, "issue", [{"number": 34}]), {"number": 34})

    def test_preflight_wait_wakes_only_after_related_pr_closes(self):
        parked = self.explicit_parked_issue(checkpoint_oid=None)
        parked.record.wake_condition = "preflight-pr:25"
        self.pc.pr_info = Mock(return_value={"state": "OPEN"})
        state, _, _ = shared_steps._read_candidate_claim(self.ctx, "issue", 34)
        self.assertEqual(state, "unavailable")
        self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, False))
        self.pc.pr_info.return_value = {"state": "CLOSED"}
        state, _, _ = shared_steps._read_candidate_claim(self.ctx, "issue", 34)
        self.assertEqual(state, "ready")
        self.assertEqual(shared_steps._wake_satisfied(self.ctx, self.ctx.shared.selected, parked), (True, True))

    def test_automatic_selector_reconsiders_preflight_wait_after_pr_closes(self):
        parked = self.explicit_parked_issue(checkpoint_oid=None)
        parked.record.wake_condition = "preflight-pr:25"
        parked.record.linked_resources = ()
        self.ctx.external_entry = "auto"
        self.ctx.external_context = {}
        self.add_issue(34, "ready")
        self.pc.pr_info = Mock(return_value={"state": "OPEN"})
        self.assertIsNone(shared_steps._choose(self.ctx))
        self.pc.pr_info.return_value = {"state": "CLOSED"}
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 34)

    def test_stale_deadline_requires_a_fresh_observation(self):
        observation = SimpleNamespace(last_observed_monotonic=99, ready_at_monotonic=100)
        self.assertFalse(shared_steps._is_stale(observation))
        observation.last_observed_monotonic = 100
        self.assertTrue(shared_steps._is_stale(observation))

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.prs, self.issues, self.claims = [], [], {}
        self.blockers = {}
        self.logs, self.label_updates = [], []
        self.bodies = {}
        self.pc = SimpleNamespace(
            REPO="sample/example", BLOCK_LABELS=set(), CFG=SimpleNamespace(branch="main"),
            is_our_author=lambda _: True, exclusion=lambda *_: None, batch_pr_reason=lambda *_: None, state_path=lambda n: self.root / str(n),
            excluded_issues=dict, build_history=dict, local_issue_work=lambda *args, **kwargs: None,
            local_issue_reconsiderable=lambda number: False,
            linked_issues=lambda pr: pr.get("links", []), NO_BUILD=self.root / "NO-BUILD",
            gh_client=lambda: SimpleNamespace(
                prs=lambda **kw: self.prs,
                issues=lambda **kw: self.issues,
                issue_dependency_counts=self.issue_dependency_counts,
                issue=self.issue_details,
                get=self.get_issue,
            ),
            log=self.logs.append,
            sh=self.issue_edit,
            github=SimpleNamespace(run=lambda args, **kwargs: self.issue_edit("gh", *args, **kwargs)),
        )
        self.pc.STOPFILE = self.root / "STOP"
        self.pick = {"eligible_labels": ["ready"], "blocked_labels": ["blocked"],
                     "dependency_managed_label": "managed", "dependency_blocked_label": "dependency-blocked",
                     "priority_order": ["high", "low"], "tie_breakers": ["oldest_issue_number"]}
        self.select = {"urgent_issue_priorities": ["high"]}
        nodes = {"shared_pick_issue": {"settings": self.pick}, "shared_select": {"settings": self.select},
                 "shared_scout": {"settings": {}}}
        self.authority = Mock()
        self.authority.read.side_effect = self.claims.get
        self.authority.observe_staleness.return_value = None
        state = SimpleNamespace(enabled=True, workflow={"nodes": nodes}, authority=self.authority, selected=None,
                                config={}, verification_delay=10, publisher_factory=None, owner=None, pr_number=None)
        self.ctx = SimpleNamespace(pc=self.pc, shared=state, external_entry="auto", external_context={},
                                   node="shared_select", pr=None)

    def get_issue(self, path, **kw):
        return {"body": self.bodies.get(int(path.rsplit("/", 1)[1]), "## Steps to reproduce\n1. run it")}

    def issue_dependency_counts(self, **kwargs):
        for blockers in self.blockers.values():
            if isinstance(blockers, Exception):
                raise blockers
        numbers = {issue["number"] for issue in self.issues} | set(self.blockers)
        selected = self.ctx.shared.selected or {}
        if type(selected.get("number")) is int:
            numbers.add(selected["number"])
        return {
            number: sum(str(blocker.get("state", "")).upper() == "OPEN" for blocker in
                        self.blockers.get(number, []))
            for number in numbers
        }

    def issue_details(self, number, **kwargs):
        row = next((issue for issue in self.issues if issue["number"] == number), None)
        if row is None:
            return None
        return {"number": number, "state": row.get("state", "OPEN"), "labels": list(row.get("labels", [])),
                "assignees": list(row.get("assignees", []))}

    def issue_edit(self, *args, **kwargs):
        number = int(args[3])
        row = next(issue for issue in self.issues if issue["number"] == number)
        labels = set(row.get("labels", []))
        for flag in ("--add-label", "--remove-label"):
            if flag not in args:
                continue
            values = args[args.index(flag) + 1].split(",")
            labels = labels | set(values) if flag == "--add-label" else labels - set(values)
        row["labels"] = sorted(labels)
        self.label_updates.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def test_bug_without_reproduction_steps_is_passed_over_until_it_has_them(self):
        self.add_issue(1, "ready", "bug")
        self.add_issue(2, "ready", "bug")
        self.bodies[1] = "It breaks sometimes. ## Evidence\nA log line."
        for body in ("## Steps to reproduce\n1. x", "### Reproduce\n`cmd`", "Repro: run `cmd`",
                     "- Exact reproduction: run `cmd`", "<!-- main-red:" + "a" * 40 + " -->",
                     "## Root cause\nThe lock is read twice.", "## Cause\nx", "Root cause: x"):
            self.bodies[2] = body
            self.assertEqual(shared_steps._choose(self.ctx)["number"], 2, body)
        self.bodies[1] = "Repro: run `cmd`"
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 1)

    def test_incomplete_bug_is_marked_once_and_mark_clears_when_repro_is_added(self):
        self.pick["blocked_labels"].append("status/needs-repro")
        self.add_issue(1, "ready", "bug")
        self.bodies[1] = "It fails sometimes."

        for _ in range(3):
            self.assertIsNone(shared_steps._choose(self.ctx))

        self.assertEqual(set(self.issues[0]["labels"]), {"ready", "bug", "status/needs-repro"})
        self.assertEqual(sum("--add-label" in call for call in self.label_updates), 1)

        self.bodies[1] = "### Steps to reproduce or root cause\nThe file is missing."
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 1)
        self.assertNotIn("status/needs-repro", self.issues[0]["labels"])
        self.assertEqual(sum("--remove-label" in call for call in self.label_updates), 1)

    def test_bug_with_root_cause_is_picked_without_a_skip_mark(self):
        self.pick["blocked_labels"].append("status/needs-repro")
        self.add_issue(1, "ready", "bug")
        self.bodies[1] = "## Root cause\nThe cache key is stale."

        self.assertEqual(shared_steps._choose(self.ctx)["number"], 1)
        self.assertEqual(self.label_updates, [])

    def test_bug_issue_template_requests_repro_steps_or_cause_under_a_recognized_heading(self):
        template = Path(__file__).resolve().parents[2] / ".github" / "ISSUE_TEMPLATE" / "bug.yml"
        self.assertIn("label: Steps to reproduce or root cause", template.read_text())
        self.assertIsNotNone(shared_steps._REPRO.search("### Steps to reproduce or root cause\nA root cause."))

    def test_only_bugs_need_reproduction_steps_and_a_request_by_number_still_builds(self):
        self.add_issue(1, "ready")
        self.bodies[1] = "Add concurrency tests."
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 1)
        self.issues.clear()
        self.add_issue(3, "ready", "bug")
        self.bodies[3] = "no steps"
        self.assertIsNone(shared_steps._choose(self.ctx))
        self.ctx.external_entry, self.ctx.external_context = "issue", {"requested_issue": 3}
        self.ctx.pr = None
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 3)

    def test_updated_bug_description_is_seen_on_the_next_selector_pass(self):
        import github

        responses = iter(("No details yet.", "Repro: run the command."))
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            body = next(responses)
            payload = json.dumps({"body": body})
            output = f'HTTP/2.0 200 OK\r\nETag: "{len(calls)}"\r\n\r\n{payload}'
            return subprocess.CompletedProcess(argv, 0, output, "")

        with patch.object(github, "login_for", return_value="fixture"), patch.object(
            github, "run", side_effect=fake_run
        ):
            client = github.Client(self.pc.REPO, self.root, env={})
            client.dry = False
            self.pc.gh_client = lambda: client
            issue = {"number": 34, "labels": [{"name": "bug"}]}

            self.assertFalse(shared_steps._has_repro(self.ctx, issue))
            self.assertTrue(shared_steps._has_repro(self.ctx, issue))
            self.assertEqual(len(calls), 2)

    def test_long_bug_description_does_not_stall_automatic_selection(self):
        root = Path(__file__).resolve().parents[2]
        script = f"""
import sys
sys.path.insert(0, {str(root / 'chain')!r})
from types import SimpleNamespace
from chain.shared_steps import _has_repro
body = "\\n" * 4000 + "No reproduction steps or named cause."
ctx = SimpleNamespace(pc=SimpleNamespace(
    REPO="sample/example",
    gh_client=lambda: SimpleNamespace(get=lambda *args, **kwargs: {{"body": body}}),
    log=lambda message: None,
))
assert _has_repro(ctx, {{"number": 1, "labels": [{{"name": "bug"}}]}}) is False
"""
        try:
            result = subprocess.run(
                [sys.executable, "-c", script], cwd=root, capture_output=True, text=True, timeout=3,
                check=False,
            )
        except subprocess.TimeoutExpired:
            self.fail("a long bug description stalled automatic selection")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_handoff_retry_bug_waits_for_reproduction_details(self):
        _, remote = self.handoff_parked_issue()
        self.add_pr(6, "high", links=[34])
        self.add_issue(34, "ready", "bug")
        self.bodies[34] = "No reproduction steps or named cause."

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            selected = shared_steps._choose(self.ctx)
            self.assertNotEqual(selected and selected["kind"], "issue")
            self.bodies[34] = "Repro: run `cmd`."
            selected = shared_steps._choose(self.ctx)

        self.assertEqual(selected["number"], 34)
        self.assertTrue(selected["handoff_retry"])

    def add_issue(self, n, *labels):
        self.issues.append({"number": n, "labels": list(labels)})

    def add_pr(self, n, *labels, links=()):
        self.prs.append({
            "number": n,
            "baseRefName": self.pc.CFG.branch,
            "isCrossRepository": False,
            "labels": list(labels),
            "author": {"login": "worker"},
            "closingIssuesReferences": [
                {"number": issue, "repository": {"nameWithOwner": self.pc.REPO}}
                for issue in links
            ],
        })

    def test_shared_picker_requires_affirmative_same_repository_and_base(self):
        self.add_pr(12, "low")
        row = self.prs[0]
        self.assertTrue(shared_steps._pr_is_candidate(self.ctx, row))
        for drift in ({"baseRefName": "release/other"}, {"baseRefName": None},
                      {"isCrossRepository": True}, {"isCrossRepository": None}):
            with self.subTest(drift=drift):
                self.assertFalse(shared_steps._pr_is_candidate(self.ctx, {**row, **drift}))

    def occupy(self, kind, n):
        key = ResourceIdentity(self.pc.REPO, kind, n)
        self.claims[key] = SimpleNamespace(record=SimpleNamespace(lifecycle=ClaimLifecycle.WORKING,
                                                                  pending_effect=None, linked_resources=()))
        return key

    def test_reopened_pr_is_selectable_on_host_that_observed_its_closure(self):
        self.add_pr(350)
        head = "a" * 40
        self.prs[0].update(state="OPEN", headRefOid=head)
        state_path = self.pc.state_path(350)
        state_path.write_text(json.dumps({"status": "CLOSED", "head": head}))
        self.pc.NO_BUILD.touch()
        selected = shared_steps._choose(self.ctx)
        self.assertIsNotNone(selected)
        self.assertEqual((selected["kind"], selected["number"]), ("pr", 350))

        for state in ("CLOSED", "MERGED", None):
            with self.subTest(state=state):
                self.prs[0]["state"] = state
                self.assertIsNone(shared_steps._choose(self.ctx))
        self.prs[0]["state"] = "OPEN"
        state_path.write_text('{"status":"CLOSED","operator_stopped":true}')
        self.assertIsNone(shared_steps._choose(self.ctx))
        state_path.write_text('{"status":"CLOSED"}')
        self.occupy(ResourceKind.PR, 350)
        self.assertIsNone(shared_steps._choose(self.ctx))

    def test_automatic_selector_claims_resting_pr_after_backoff(self):
        self.add_pr(470, "low")
        head = "a" * 40
        self.prs[0].update(
            state="OPEN", headRefOid=head, headRefName="feature"
        )
        self.pc.state_path(470).write_text(
            json.dumps({"status": "RESTING", "head": head, "rest_until": 0})
        )
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, 470)
        self.claims[resource] = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation="resting-generation",
                wake_condition="status:RESTING",
                pending_effect=None,
                checkpoint_oid="resting-checkpoint",
            ),
            oid="resting-oid",
        )
        self.pc.pr_info = Mock(
            return_value={"state": "OPEN", "headRefOid": head}
        )
        self.pc.branch_head = lambda info: info["headRefOid"]

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=None
        ):
            selected = shared_steps.shared_select(self.ctx, {})

        self.assertEqual(selected, "pr")
        self.assertEqual(self.ctx.shared.selected["number"], 470)

    def add_resting_pr(self, number, current_head, saved_head, rest_until):
        self.add_pr(number, "low")
        self.prs[-1].update(
            state="OPEN", headRefOid=current_head, headRefName="feature"
        )
        self.pc.state_path(number).write_text(
            json.dumps(
                {"status": "RESTING", "head": saved_head, "rest_until": rest_until}
            )
        )
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, number)
        self.claims[resource] = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation=f"resting-generation-{number}",
                wake_condition="status:RESTING",
                pending_effect=None,
                checkpoint_oid="resting-checkpoint",
            ),
            oid=f"resting-oid-{number}",
        )
        self.pc.pr_info = Mock(
            return_value={"state": "OPEN", "headRefOid": current_head}
        )
        self.pc.branch_head = lambda info: info["headRefOid"]

    def add_batch_ready_pr(self, number, current_head, approved_head, *, in_open_group=False):
        self.pc.CFG.land_mode = "batch"
        self.pc.DRY = False
        self.add_pr(number, "low")
        self.prs[-1].update(
            state="OPEN",
            headRefOid=current_head,
            headRefName="feature",
            reviewDecision="APPROVED",
        )
        saved_state = {
            "status": "BATCH-READY",
            "head": approved_head,
            "gate_head": approved_head,
            "reviewer": "review, audit",
        }
        self.pc.state_path(number).write_text(json.dumps(saved_state), encoding="utf-8")
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, number)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation=f"batch-ready-generation-{number}",
                wake_condition="status:BATCH-READY",
                pending_effect=None,
                checkpoint_oid="batch-ready-checkpoint",
            ),
            oid=f"batch-ready-oid-{number}",
        )
        self.claims[resource] = snapshot
        remote = SimpleNamespace(
            claim_snapshot=snapshot,
            manifest={"workflow_state": {"saved_state": saved_state}},
        )
        self.pc.pr_info = Mock(
            return_value={
                "number": number,
                "state": "OPEN",
                "headRefOid": current_head,
                "headRefName": "feature",
                "baseRefName": "main",
                "author": {"login": "worker"},
                "isCrossRepository": False,
            }
        )
        self.pc.branch_head = lambda info: info["headRefOid"]
        self.pc.batch_member_reason = lambda candidate: (
            "open merge-flow batch member" if in_open_group and candidate == number else None
        )
        return snapshot, remote, saved_state

    def test_automatic_picker_leaves_same_head_batch_approval_for_batch_landing(self):
        _snapshot, remote, _saved_state = self.add_batch_ready_pr(481, "a" * 40, "a" * 40)

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=remote
        ):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "none")

    def test_automatic_picker_takes_moved_batch_approval_for_a_fresh_review(self):
        _snapshot, remote, _saved_state = self.add_batch_ready_pr(482, "b" * 40, "a" * 40)

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=remote
        ):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")

        self.assertEqual(self.ctx.shared.selected["number"], 482)

    def test_automatic_picker_keeps_moved_batch_member_with_its_open_group(self):
        _snapshot, remote, _saved_state = self.add_batch_ready_pr(
            483, "b" * 40, "a" * 40, in_open_group=True
        )

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=remote
        ):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "none")

    def test_numbered_start_takes_changed_batch_head_but_not_unchanged_head(self):
        for current_head, expected in (("a" * 40, "error"), ("b" * 40, "pr_acquired")):
            with self.subTest(current_head=current_head):
                self.prs.clear()
                self.claims.clear()
                self.ctx.shared.selected = None
                snapshot, remote, _saved_state = self.add_batch_ready_pr(
                    484, current_head, "a" * 40
                )
                self.ctx.external_entry = "run"
                self.ctx.external_context = {"requested_pr": 484}
                self.ctx.pr = 484
                def acquire(_resource, _environment, _run, claim_resource=snapshot.record.resource, **kwargs):
                    if not kwargs["wake_condition_satisfied"]:
                        raise RuntimeError("parked resource requires its wake condition")
                    return SimpleNamespace(
                        record=SimpleNamespace(
                            resource=claim_resource,
                            lifecycle=ClaimLifecycle.CLAIMED,
                            generation="new-generation",
                        ),
                        oid="new-claim-oid",
                    )

                acquire = Mock(side_effect=acquire)
                self.authority.acquire = acquire

                with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote), patch.object(
                    shared_steps, "_run_identity", return_value=("host", "run")
                ):
                    self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")
                    result = shared_steps.shared_claim(self.ctx, {})

                self.assertEqual(result, expected)
                self.assertEqual(
                    acquire.call_args.kwargs["wake_condition_satisfied"], current_head != "a" * 40
                )
                if current_head != "a" * 40:
                    self.ctx.shared.verified = True
                    self.ctx.shared.owner = SimpleNamespace(kind="pr", number=484, snapshot=snapshot)
                    self.ctx.shared.restored_state = {
                        "saved_state": _saved_state,
                        "counts": {"rounds": 2},
                    }
                    self.ctx.counts = {"rounds": 2}
                    self.ctx.pc.STOPFILE = self.root / "STOP"
                    self.ctx.pr = 484
                    self.ctx.info = None
                    self.assertEqual(shared_steps.shared_resume_dispatch(self.ctx, {}), "new_pr")

    def test_numbered_start_cannot_take_a_moved_batch_member_from_its_open_group(self):
        _snapshot, remote, _saved_state = self.add_batch_ready_pr(
            485, "b" * 40, "a" * 40, in_open_group=True
        )
        self.ctx.external_entry = "run"
        self.ctx.external_context = {"requested_pr": 485}
        self.ctx.pr = 485
        acquire = Mock(side_effect=RuntimeError("parked resource requires its wake condition"))
        self.authority.acquire = acquire

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote), patch.object(
            shared_steps, "_run_identity", return_value=("host", "run")
        ):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "error")

        self.assertFalse(acquire.call_args.kwargs["wake_condition_satisfied"])

    def test_automatic_selector_leaves_resting_pr_inside_backoff_alone(self):
        head = "b" * 40
        self.add_resting_pr(471, head, head, 9_999_999_999)

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=None
        ):
            selected = shared_steps.shared_select(self.ctx, {})

        self.assertEqual(selected, "none")

    def test_automatic_selector_wakes_resting_pr_when_head_changes(self):
        self.add_resting_pr(472, "c" * 40, "b" * 40, 9_999_999_999)

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=None
        ):
            selected = shared_steps.shared_select(self.ctx, {})

        self.assertEqual(selected, "pr")
        self.assertEqual(self.ctx.shared.selected["number"], 472)

    def test_auto_woken_resting_pr_is_claimed_with_satisfied_wake(self):
        head = "e" * 40
        self.add_resting_pr(474, head, head, 0)
        self.pc.DRY = False
        self.pc.pr_info.return_value.update(
            {
                "headRefName": "feature",
                "baseRefName": "main",
                "author": {"login": "worker"},
                "isCrossRepository": False,
            }
        )
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, 474)
        self.authority.acquire.return_value = SimpleNamespace(
            record=SimpleNamespace(resource=resource, generation="new-generation"),
            oid="new-oid",
        )

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=None
        ), patch.object(shared_steps, "_run_identity", return_value=("host", "run")):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "pr_acquired")

        self.assertTrue(self.authority.acquire.call_args.kwargs["wake_condition_satisfied"])
        self.assertEqual(self.authority.acquire.call_args.kwargs["expected_oid"], "resting-oid-474")

    def test_automatic_selector_wakes_remote_only_resting_checkpoint(self):
        head = "f" * 40
        self.add_resting_pr(475, head, head, 0)
        state_path = self.pc.state_path(475)
        state_path.unlink()
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, 475)
        snapshot = self.claims[resource]
        remote = SimpleNamespace(
            claim_snapshot=snapshot,
            manifest={
                "workflow_state": {
                    "saved_state": {
                        "status": "RESTING",
                        "head": head,
                        "rest_until": 0,
                    }
                }
            },
        )

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=remote
        ):
            selected = shared_steps.shared_select(self.ctx, {})

        self.assertEqual(selected, "pr")
        self.assertEqual(self.ctx.shared.selected["number"], 475)

    def test_automatic_selector_leaves_person_waiting_states_untouched(self):
        for number, status in enumerate(
            ("NEEDS-PERSON", "STUCK", "POLICY-HOLD", "AWAIT-HUMAN"), start=473
        ):
            with self.subTest(status=status):
                self.prs.clear()
                self.issues.clear()
                self.add_pr(number, "low")
                self.prs[0].update(state="OPEN", headRefOid="d" * 40)
                self.pc.state_path(number).write_text(
                    json.dumps({"status": status, "head": "d" * 40})
                )
                with patch.object(shared_steps, "_register_environment"):
                    self.assertEqual(shared_steps.shared_select(self.ctx, {}), "none")

    def test_automatic_selector_wakes_changed_human_gate(self):
        number = 476
        old_head, new_head = "a" * 40, "b" * 40
        self.add_pr(number, "low")
        self.prs[0].update(state="OPEN", headRefOid=new_head)
        saved_state = {"status": "AWAIT-HUMAN", "gate_head": old_head, "gate_at": "gate-time"}
        self.pc.state_path(number).write_text(json.dumps(saved_state), encoding="utf-8")
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, number)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation="human-gate-generation",
                wake_condition="status:AWAIT-HUMAN",
                pending_effect=None,
            ),
            oid="human-gate-oid",
        )
        self.claims[resource] = snapshot
        self.pc.pr_info = Mock(return_value={"state": "OPEN", "headRefOid": new_head})
        self.pc.branch_head = lambda info: info["headRefOid"]

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=None
        ):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")

        self.assertEqual(self.ctx.shared.selected["number"], number)

    def test_automatic_selector_rechecks_config_park_after_capability_is_configured(self):
        number = 578
        head = "f" * 40
        reason = "no escalation agent is set up"
        self.add_pr(number, "low")
        self.prs[0].update(state="OPEN", headRefOid=head, headRefName="feature")
        saved_state = {
            "status": "NEEDS-PERSON",
            "head": head,
            "why": reason,
            "chain_label": "chain/needs-person",
            "needs_person_config_version": "before-escalation-was-configured",
        }
        self.pc.state_path(number).write_text(json.dumps(saved_state))
        self.pc.pr_info = Mock(return_value={"state": "OPEN", "headRefOid": head})
        self.pc.branch_head = lambda info: info["headRefOid"]
        self.ctx.a = SimpleNamespace(escalate_model="configured-model")
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, number)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation="needs-person-generation",
                wake_condition="status:NEEDS-PERSON",
                park_reason=reason,
                pending_effect=None,
                checkpoint_oid="needs-person-checkpoint",
            ),
            oid="needs-person-oid",
        )
        self.claims[resource] = snapshot
        remote = SimpleNamespace(
            claim_snapshot=snapshot,
            manifest={"workflow_state": {"saved_state": saved_state}},
        )

        with patch.object(shared_steps, "_register_environment"), patch.object(
            shared_steps, "_read_remote_checkpoint", return_value=remote
        ):
            selected = shared_steps.shared_select(self.ctx, {})

        self.assertEqual(selected, "pr")
        self.assertEqual(self.ctx.shared.selected["number"], number)

    def explicit_parked_issue(self, *, checkpoint_oid="checkpoint-oid"):
        self.pc.DRY = False
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.ISSUE, 34)
        record = SimpleNamespace(
            resource=resource,
            lifecycle=ClaimLifecycle.WAITING,
            generation="previous-generation",
            run_id="previous-run",
            wake_condition="status:BUILD-FAILED",
            pending_effect=None,
            checkpoint_oid=checkpoint_oid,
            owned_branch_ref="refs/heads/fix/issue-34-fixture",
        )
        parked = SimpleNamespace(record=record, oid="parked-oid")
        self.claims[resource] = parked
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {
            "requested_issue": 34,
            "environment_id": "retry-host",
            "run_id": "retry-run",
        }
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.pc.gh_json = Mock(return_value={
            "number": 34,
            "title": "fixture",
            "body": "",
            "state": "OPEN",
            "labels": [{"name": "ready"}],
            "assignees": [],
        })
        self.authority.acquire.return_value = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                lifecycle=ClaimLifecycle.CLAIMED,
                generation="retry-generation",
                run_id="retry-run",
                environment_id="retry-host",
            ),
            oid="retry-oid",
        )
        return parked

    def handoff_parked_issue(self, *, checkpoint_issue=34):
        self.pc.DRY = False
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.ISSUE, 34)
        record = SimpleNamespace(
            resource=resource,
            lifecycle=ClaimLifecycle.WAITING,
            generation="handoff-generation",
            run_id="handoff-run",
            stage="shared_handoff",
            wake_condition="status:RECOVERY-RETRY",
            pending_effect=None,
            handoff_status=None,
            handoff_operation_id=None,
            handoff_resource=None,
            checkpoint_oid="handoff-checkpoint",
            owned_branch_ref="refs/heads/fix/issue-34-fixture",
            linked_resources=(),
        )
        parked = SimpleNamespace(record=record, oid="handoff-parked-oid")
        self.claims[resource] = parked
        self.ctx.external_entry = "auto"
        self.ctx.external_context = {"environment_id": "retry-host", "run_id": "retry-run"}
        self.pc.gh_json = Mock(return_value={
            "number": 34,
            "title": "fixture",
            "body": "",
            "state": "OPEN",
            "labels": [{"name": "ready"}],
            "assignees": [],
        })
        self.pc.shared_existing_issue_pr = Mock(return_value={
            "number": 6,
            "state": "OPEN",
            "headRefName": "fix/issue-34-fixture",
            "headRefOid": "a" * 40,
            "baseRefName": "main",
            "isCrossRepository": False,
            "author": {"login": "worker"},
            "body": "Fixes #34",
        })
        remote = SimpleNamespace(
            claim_snapshot=parked,
            manifest={
                "workflow_state": {
                    "node": "shared_build",
                    "issue": {
                        "number": checkpoint_issue,
                        "branch": "fix/issue-34-fixture",
                    },
                    "saved_state": {"status": "PR-OPENED", "branch": "fix/issue-34-fixture"},
                }
            },
        )
        return parked, remote

    def test_busy_urgent_issue_and_pr_do_not_starve_free_candidates(self):
        self.add_pr(11, "low")
        self.add_pr(12, "low")
        self.add_issue(1, "ready", "high")
        self.add_issue(2, "ready", "high")
        self.occupy(ResourceKind.ISSUE, 1)
        self.occupy(ResourceKind.PR, 11)
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 2)
        self.assertEqual(self.ctx.shared.candidate_pr["number"], 12)
        self.select["urgent_issue_priorities"] = []
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 12)
        self.select["urgent_issue_priorities"] = ["high"]
        self.select["urgent_issue_preempts_lower_priority_pr"] = False
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 12)

    def test_auto_picker_skips_pending_effect_and_unrestorable_stale_issue(self):
        cases = (
            (ClaimLifecycle.WORKING, True, False),
            (ClaimLifecycle.WORKING, False, True),
            (ClaimLifecycle.STALE, False, True),
        )
        for lifecycle, pending, stale in cases:
            with self.subTest(lifecycle=lifecycle.value, pending=pending, stale=stale):
                self.issues.clear()
                self.claims.clear()
                self.add_issue(1, "ready", "high")
                self.add_issue(2, "ready", "high")
                key = self.occupy(ResourceKind.ISSUE, 1)
                if pending:
                    self.claims[key].record.pending_effect = {"kind": "github-timeline"}
                    self.ctx.external_context = {"preview": True}
                    restore = patch.object(shared_steps, "_reconcile_pending_effect", return_value=False)
                else:
                    self.claims[key].record.lifecycle = lifecycle
                    self.claims[key].record.checkpoint_oid = "a" * 40
                    self.authority.observe_staleness.return_value = SimpleNamespace(stale=True)
                    restore = patch.object(shared_steps, "_can_restore_claim", return_value=False)
                with restore:
                    self.assertEqual(shared_steps._choose(self.ctx)["number"], 2)
                self.ctx.external_context = {}
                self.authority.observe_staleness.return_value = None

    def test_auto_picker_skips_held_or_merged_issue_branches(self):
        self.add_issue(1, "ready", "high")
        self.add_issue(2, "ready", "high")
        self.add_issue(3, "ready", "high")
        self.pc.issue_branch_statuses = lambda _issues: {
            1: {"held": True, "merged": False},
            2: {"held": False, "merged": True},
            3: {"held": False, "merged": False, "branches": [{"state": "NO_PR"}]},
        }

        self.assertEqual(shared_steps._choose(self.ctx)["number"], 3)

    def test_selected_branch_survives_claim_refresh(self):
        self.pc.REPO = "sample/example"
        self.pc.gh_json = Mock(return_value={
            "number": 34,
            "title": "branch survives",
            "state": "OPEN",
            "labels": [],
        })
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}

        def refresh_claim(ctx, _kind, _number):
            ctx.shared.selected = {**ctx.shared.selected, "route": "ready"}
            return "ready"

        with patch.object(shared_steps, "_route_candidate", side_effect=refresh_claim):
            result = shared_steps.shared_pick_issue(self.ctx, {})

        self.assertEqual(result, "picked")
        self.assertEqual(self.ctx.shared.selected["branch"], "fix/issue-34-branch-survives")

    def test_shared_reconcile_ignores_a_confirmed_stale_unbound_branch(self):
        issue = {"number": 34, "state": "OPEN"}
        old_branch = "fix/issue-34-old-title"
        owner = SimpleNamespace(
            kind="issue",
            number=34,
            snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref="refs/heads/fix/issue-34-retry-a1b2c3d4")),
        )
        self.ctx.shared.owner = owner
        self.ctx.shared.verified = True
        self.pc.REPO = "sample/example"
        self.pc.CHECKOUT = self.root / "checkout"
        self.pc.gh_json = Mock(return_value=issue)
        self.pc.shared_existing_issue_pr = Mock(return_value=None)
        self.pc.issue_branch_statuses = Mock(return_value={
            34: {
                "held": False,
                "merged": False,
                "branches": [{"branch": old_branch, "held": False, "merged": False}],
            },
        })
        self.pc.sh = Mock(return_value=SimpleNamespace(stdout=f"{'a' * 40}\trefs/heads/{old_branch}\n"))

        self.assertEqual(shared_steps.shared_reconcile(self.ctx, {}), "issue_without_pr")
        self.pc.shared_existing_issue_pr.assert_called_once_with(34)
        self.pc.issue_branch_statuses.assert_called_once_with([issue])

    def test_shared_reconcile_skips_when_any_matching_branch_has_merged_pr(self):
        issue = {"number": 34, "state": "OPEN", "title": "merged sibling", "labels": []}
        branches = [
            {"number": 34, "branch": "fix/issue-34-a-closed", "sha": "a" * 40},
            {"number": 34, "branch": "fix/issue-34_z-merged", "sha": "b" * 40},
        ]
        pull_requests = [
            {"number": 899, "headRefName": branches[0]["branch"], "state": "CLOSED", "isCrossRepository": False},
            {"number": 900, "headRefName": branches[1]["branch"], "state": "MERGED",
             "mergedAt": "2026-12-01T00:00:00Z", "isCrossRepository": False},
        ]
        statuses = issue_branches.classify_issue_branches(branches, pull_requests, {}, 3, {34: "OPEN"})
        self.assertTrue(statuses[34]["merged"])
        owner = SimpleNamespace(
            kind="issue",
            number=34,
            snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref=None)),
        )
        self.ctx.shared.owner = owner
        self.ctx.shared.verified = True
        self.pc.REPO = "sample/example"
        self.pc.CHECKOUT = self.root / "checkout"
        self.pc.gh_json = Mock(return_value=issue)
        self.pc.shared_existing_issue_pr = Mock(return_value=None)
        self.pc.issue_branch_statuses = Mock(return_value=statuses)
        refs = "".join(f"{row['sha']}\trefs/heads/{row['branch']}\n" for row in branches)
        self.pc.sh = Mock(return_value=SimpleNamespace(stdout=refs))

        result = shared_steps.shared_reconcile(self.ctx, {})

        self.assertEqual(result, "unknown")
        self.assertIn("MERGED PR #900", self.ctx.why)
        self.pc.issue_branch_statuses.assert_called_once_with([issue])

    def test_issue_priority_and_tie_breaker_order_are_configurable(self):
        self.add_issue(1, "ready", "low")
        self.add_issue(2, "ready", "high")
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 2)
        self.pick["priority_order"] = ["low", "high"]
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 1)

        self.issues.clear()
        self.add_issue(1, "ready", "high")
        self.add_issue(2, "ready", "high", "bug")
        self.pick["tie_breakers"] = ["bug", "oldest_issue_number"]
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 2)
        self.pick["tie_breakers"] = ["oldest_issue_number", "bug"]
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 1)

        self.issues.clear()
        self.add_pr(3, "low")
        self.add_issue(4, "ready", "high")
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 3)
        self.pick["priority_order"] = ["high", "low"]
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 4)

    def test_equal_priority_issue_does_not_preempt_eligible_pr(self):
        self.add_pr(3, "high")
        self.add_issue(4, "ready", "high")
        self.assertEqual(shared_steps._choose(self.ctx)["kind"], "pr")

    def test_shared_scout_uses_workflow_issue_cap_without_mutating_cli_args(self):
        self.ctx.node = "shared_scout"
        self.ctx.a = SimpleNamespace(scout_max=17, scout_model="model")
        self.ctx.shared.workflow["nodes"]["shared_scout"]["settings"] = {
            "max_issues_per_run": 2,
            "minimum_interval_seconds": 60,
        }
        self.pc.DRY = False
        self.pc.scout = Mock(return_value="SCOUT-FOUND-NOTHING")
        snapshot = SimpleNamespace(record=SimpleNamespace(generation="generation"))
        authority = Mock()
        authority.read.return_value = None
        authority.acquire.return_value = snapshot
        authority.verify_after_delay.return_value = True
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_resource", return_value=object()), \
                patch.object(shared_steps, "_run_identity", return_value=("environment", "run")), \
                patch.object(shared_steps, "_activate"):
            self.assertEqual(shared_steps.shared_scout(self.ctx, {}), "finished")
        received = self.pc.scout.call_args.args[0]
        self.assertEqual(received.scout_max, 2)
        self.assertEqual(self.ctx.a.scout_max, 17)

    def test_explicit_scout_cap_can_narrow_workflow_cap(self):
        self.ctx.node = "shared_scout"
        self.ctx.a = SimpleNamespace(scout_max=2, scout_model="model")
        self.ctx.shared.workflow["nodes"]["shared_scout"]["settings"] = {"max_issues_per_run": 5}
        self.pc.DRY = False
        self.pc.scout = Mock(return_value="SCOUT-FOUND-NOTHING")
        snapshot = SimpleNamespace(record=SimpleNamespace(generation="generation"))
        authority = Mock()
        authority.read.return_value = None
        authority.acquire.return_value = snapshot
        authority.verify_after_delay.return_value = True
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_resource", return_value=object()), \
                patch.object(shared_steps, "_run_identity", return_value=("environment", "run")), \
                patch.object(shared_steps, "_activate"):
            self.assertEqual(shared_steps.shared_scout(self.ctx, {}), "finished")
        self.assertEqual(self.pc.scout.call_args.args[0].scout_max, 2)

    def test_no_scout_cli_cap_uses_workflow_cap_above_legacy_default(self):
        self.ctx.node = "shared_scout"
        self.ctx.a = SimpleNamespace(scout_max=None, scout_model="model")
        self.ctx.shared.workflow["nodes"]["shared_scout"]["settings"] = {"max_issues_per_run": 8}
        self.pc.DRY = False
        self.pc.scout = Mock(return_value="SCOUT-FOUND-NOTHING")
        snapshot = SimpleNamespace(record=SimpleNamespace(generation="generation"))
        authority = Mock()
        authority.read.return_value = None
        authority.acquire.return_value = snapshot
        authority.verify_after_delay.return_value = True
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_resource", return_value=object()), \
                patch.object(shared_steps, "_run_identity", return_value=("environment", "run")), \
                patch.object(shared_steps, "_activate"):
            self.assertEqual(shared_steps.shared_scout(self.ctx, {}), "finished")
        self.assertEqual(self.pc.scout.call_args.args[0].scout_max, 8)

    def test_shared_scout_interval_uses_configured_seconds(self):
        self.ctx.node = "shared_scout"
        self.ctx.a = SimpleNamespace(scout_max=5)
        self.ctx.shared.workflow["nodes"]["shared_scout"]["settings"] = {
            "max_issues_per_run": 5,
            "minimum_interval_seconds": 60,
        }
        self.pc.DRY = False
        self.pc.scout = Mock(return_value="SCOUT-FOUND-NOTHING")
        prior = SimpleNamespace(
            record=SimpleNamespace(lifecycle=ClaimLifecycle.RELEASED, stage="scout:880000")
        )
        authority = Mock()
        authority.read.return_value = prior
        snapshot = SimpleNamespace(record=SimpleNamespace(generation="generation"))
        authority.acquire.return_value = snapshot
        authority.verify_after_delay.return_value = True
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_resource", return_value=object()), \
                patch.object(shared_steps, "_run_identity", return_value=("environment", "run")), \
                patch.object(shared_steps.time, "time", return_value=1000), \
                patch.object(shared_steps, "_activate"):
            # The last recorded scout was 120 seconds ago, so a 60 second setting permits it.
            self.assertEqual(shared_steps.shared_scout(self.ctx, {}), "finished")
        authority.acquire.assert_called_once()

    def test_zero_scout_cap_skips_without_claiming(self):
        self.ctx.node = "shared_scout"
        self.pc.DRY = False
        self.pc.scout = Mock()
        for requested, policy in ((5, 0), (0, 5), (-1, 5)):
            with self.subTest(requested=requested, policy=policy):
                self.ctx.a = SimpleNamespace(scout_max=requested)
                self.ctx.shared.workflow["nodes"]["shared_scout"]["settings"] = {"max_issues_per_run": policy}
                self.assertEqual(shared_steps.shared_scout(self.ctx, {}), "skipped")
        self.authority.acquire.assert_not_called()
        self.pc.scout.assert_not_called()

    def test_no_build_flip_keeps_free_pr_and_enters_its_claim_path(self):
        self.add_pr(12, "low")
        self.add_issue(2, "ready", "high")
        with patch.object(shared_steps, "_register_environment"):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "issue")
            self.pc.NO_BUILD.touch()
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "pr_fallback")
            self.assertEqual(shared_steps.shared_candidate_reconcile(self.ctx, {}), "ready")
            self.assertEqual(self.ctx.shared.pr_number, 12)
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")
            self.assertEqual(shared_steps.shared_candidate_reconcile(self.ctx, {}), "ready")

    def test_pick_reports_remote_owner_and_never_finishes_pending_writes(self):
        import re
        self.add_pr(11, "low")
        self.add_pr(12, "low")
        self.add_pr(13, "low")
        for pr in self.prs:
            pr.update(additions=2, deletions=1, files=[])
        self.pc.UI_RE = re.compile("ui")
        first = self.occupy(ResourceKind.PR, 11)
        self.claims[first].record.environment_id = "other-host"
        self.claims[first].record.pending_effect = {"kind": "github-timeline"}
        third = self.occupy(ResourceKind.PR, 13)
        self.claims[third].record.environment_id = "other-host"
        with patch.object(shared_steps.config, "SHARED_CONFIG", {"workflow": self.ctx.shared.workflow}), \
                patch.object(shared_steps, "_new_authority", return_value=self.authority), \
                patch.object(shared_steps, "_reconcile_pending_effect", side_effect=AssertionError):
            rows = shared_steps.preview_prs(self.pc)
        self.assertEqual([row["owner"] for row in rows], [
            "shared working on other-host", None, "shared working on other-host"
        ])
        self.authority.observe_staleness.assert_not_called()

    def test_pick_preview_shows_changed_await_human_head_as_available(self):
        self.add_pr(41, "low")
        saved = {"status": "AWAIT-HUMAN", "gate_head": "a" * 40, "gate_at": "gate-time"}
        self.prs[0].update(state="OPEN", headRefOid="b" * 40, additions=2, deletions=1, files=[])
        self.pc.state_path(41).write_text(json.dumps(saved), encoding="utf-8")
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, 41)
        snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=resource,
                generation="parked-generation",
                lifecycle=ClaimLifecycle.WAITING,
                wake_condition="status:AWAIT-HUMAN",
                pending_effect=None,
            ),
            oid="parked-oid",
        )
        self.claims[resource] = snapshot
        remote = SimpleNamespace(
            claim_snapshot=snapshot,
            manifest={"workflow_state": {"saved_state": saved}},
        )
        self.pc.pr_info = Mock(return_value={"headRefOid": "b" * 40})
        self.pc.branch_head = lambda info: info["headRefOid"]

        with patch.object(shared_steps.config, "SHARED_CONFIG", {"workflow": self.ctx.shared.workflow}), \
                patch.object(shared_steps, "_new_authority", return_value=self.authority), \
                patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            rows = shared_steps.preview_prs(self.pc)

        self.assertIsNone(rows[0]["owner"])

    def test_paused_explicit_issue_never_writes_a_claim(self):
        self.ctx.external_entry = "issue"
        self.ctx.pr = 34
        self.ctx.shared.candidate_pr = None
        self.pc.NO_BUILD.touch()
        self.assertEqual(shared_steps.shared_select(self.ctx, {}), "build_disabled")
        selected = {"kind": "issue", "number": 34, "requested": True}
        for step in (shared_steps.shared_pick_issue, shared_steps.shared_claim):
            self.ctx.shared.selected = selected
            self.assertEqual(step(self.ctx, {}), "build_disabled")
        self.ctx.shared.selected = selected
        self.ctx.shared.stale_observation = object()
        self.assertEqual(shared_steps.shared_recover(self.ctx, {}), "unsafe_or_unavailable")
        self.assertFalse(self.authority.method_calls)

    def test_explicit_issue_with_live_owner_routes_to_claimed(self):
        self.occupy(ResourceKind.ISSUE, 34)
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {"requested_issue": 34}
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.pc.gh_json = Mock(return_value={
            "number": 34, "title": "fixture", "body": "", "state": "OPEN"
        })

        self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "unavailable")
        self.assertEqual(self.ctx.shared.selected["route"], "unavailable")
        self.authority.acquire.assert_not_called()

    def test_explicit_issue_with_pending_effect_routes_to_recovery_retry(self):
        key = self.occupy(ResourceKind.ISSUE, 34)
        self.claims[key].record.pending_effect = {"kind": "github-timeline"}
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {"requested_issue": 34}
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.pc.gh_json = Mock(return_value={
            "number": 34, "title": "fixture", "body": "", "state": "OPEN"
        })

        with patch.object(shared_steps, "_reconcile_pending_effect", return_value=False):
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "unresolved")
        self.assertIn("pending provider effect", self.ctx.why)
        self.authority.acquire.assert_not_called()

    def test_explicit_issue_with_incompatible_stale_checkpoint_routes_to_recovery_retry(self):
        for lifecycle in (ClaimLifecycle.WORKING, ClaimLifecycle.STALE):
            with self.subTest(lifecycle=lifecycle.value):
                self.claims.clear()
                key = self.occupy(ResourceKind.ISSUE, 34)
                self.claims[key].record.lifecycle = lifecycle
                self.claims[key].record.checkpoint_oid = "a" * 40
                self.authority.observe_staleness.return_value = SimpleNamespace(stale=True)
                self.ctx.external_entry = "issue"
                self.ctx.external_context = {"requested_issue": 34}
                self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
                self.pc.gh_json = Mock(return_value={
                    "number": 34, "title": "fixture", "body": "", "state": "OPEN"
                })

                with patch.object(shared_steps, "_can_restore_claim", return_value=False):
                    self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "unresolved")
                self.authority.acquire.assert_not_called()

    def test_explicit_issue_with_unreadable_owner_routes_to_recovery_retry(self):
        self.authority.read.side_effect = RuntimeError("remote ref unavailable")
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {"requested_issue": 34}
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.pc.gh_json = Mock(return_value={
            "number": 34, "title": "fixture", "body": "", "state": "OPEN"
        })

        self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "unresolved")
        self.assertIn("cannot read shared issue ownership", self.ctx.why)
        self.authority.acquire.assert_not_called()

    def test_explicit_issue_with_completed_claim_keeps_error_terminal(self):
        key = self.occupy(ResourceKind.ISSUE, 34)
        self.claims[key].record.lifecycle = ClaimLifecycle.COMPLETE
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {"requested_issue": 34}
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.pc.gh_json = Mock(return_value={
            "number": 34, "title": "fixture", "body": "", "state": "OPEN"
        })

        self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "error")

    def test_explicit_build_failed_retry_uses_confirmed_checkpoint_not_its_saved_status(self):
        parked = self.explicit_parked_issue()
        remote = SimpleNamespace(
            claim_snapshot=parked,
            manifest={"workflow_state": {"saved_state": {"status": "BUILDING"}}},
        )

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote) as read_checkpoint:
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "picked")
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "issue_acquired")

        read_checkpoint.assert_called_once()
        self.assertEqual(
            self.authority.acquire.call_args.kwargs["wake_condition_satisfied"], True
        )
        self.assertEqual(self.authority.acquire.call_args.kwargs["expected_oid"], "parked-oid")

    def test_explicit_build_failed_retry_allows_authoritative_record_without_checkpoint(self):
        self.explicit_parked_issue(checkpoint_oid=None)

        with patch.object(shared_steps, "_read_remote_checkpoint", side_effect=AssertionError):
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "picked")
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "issue_acquired")

        self.assertTrue(self.authority.acquire.call_args.kwargs["wake_condition_satisfied"])

    def test_explicit_build_failed_retry_needs_confirmed_checkpoint_when_claim_has_one(self):
        self.explicit_parked_issue()
        self.authority.acquire.side_effect = RuntimeError("wake must not proceed")
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=None):
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "picked")
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "error")

        self.assertFalse(self.authority.acquire.call_args.kwargs["wake_condition_satisfied"])

    def test_automatic_issue_selection_cannot_wake_build_failed_park(self):
        parked = self.explicit_parked_issue()
        self.ctx.external_entry = "auto"
        selected = {"kind": "issue", "number": 34, "requested": False}
        remote = SimpleNamespace(
            claim_snapshot=parked,
            manifest={"workflow_state": {"saved_state": {"status": "BUILDING"}}},
        )

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(self.ctx, selected, parked)

        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_handoff_recovery_auto_selects_linked_issue_and_claims_without_rebuilding(self):
        parked, remote = self.handoff_parked_issue()
        self.add_pr(6, "high", links=[34])
        self.add_issue(34, "ready", "high")
        self.authority.acquire.return_value = SimpleNamespace(
            record=SimpleNamespace(
                resource=parked.record.resource,
                lifecycle=ClaimLifecycle.CLAIMED,
                generation="new-handoff-generation",
                run_id="retry-run",
                environment_id="retry-host",
                owned_branch_ref=parked.record.owned_branch_ref,
            ),
            oid="new-handoff-oid",
        )

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            selected = shared_steps._choose(self.ctx)
            self.assertEqual(selected["kind"], "issue")
            self.assertEqual(selected["number"], 34)
            self.assertTrue(selected["handoff_retry"])
            self.assertEqual(selected["handoff_pr"]["number"], 6)

            self.ctx.shared.selected = selected
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "picked")
            self.assertTrue(self.ctx.shared.handoff_retry)
            self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "issue_acquired")

        self.assertTrue(self.authority.acquire.call_args.kwargs["wake_condition_satisfied"])
        self.assertEqual(
            self.authority.acquire.call_args.kwargs["owned_branch_ref"],
            "refs/heads/fix/issue-34-fixture",
        )

        self.ctx.shared.owner = SimpleNamespace(
            kind="issue", number=34, snapshot=parked, resource=parked.record.resource
        )
        self.ctx.shared.verified = True
        self.assertEqual(shared_steps.shared_reconcile(self.ctx, {}), "issue_with_pr")
        self.assertEqual(self.ctx.shared.selected["number"], 6)

        self.pc.shared_existing_issue_pr.return_value = None
        self.pc.sh = Mock(side_effect=AssertionError("handoff retry must not rebuild"))
        self.assertEqual(shared_steps.shared_reconcile(self.ctx, {}), "unknown")
        self.pc.sh.assert_not_called()

    def test_existing_issue_branch_without_pr_reconciles_without_restored_state(self):
        branch = "fix/issue-34-fixture"
        self.ctx.shared.owner = SimpleNamespace(
            kind="issue",
            number=34,
            snapshot=SimpleNamespace(
                record=SimpleNamespace(owned_branch_ref=f"refs/heads/{branch}")
            ),
        )
        self.ctx.shared.verified = True
        self.pc.gh_json = lambda *_args: {"number": 34, "state": "OPEN"}
        self.pc.shared_existing_issue_pr = lambda _number: None
        self.pc.CHECKOUT = self.root / "checkout"
        self.pc.sh = Mock(
            return_value=SimpleNamespace(
                stdout=f"{'a' * 40}\trefs/heads/{branch}\n"
            )
        )
        self.pc.reconcile_issue_branch = Mock(return_value={"no_pr": True})

        self.assertFalse(hasattr(self.ctx.shared, "restored_state"))
        self.ctx.why = ""
        self.assertEqual(
            shared_steps.shared_reconcile(self.ctx, {}),
            "issue_without_pr",
            self.ctx.why,
        )
        self.assertEqual(
            self.ctx.shared.restored_state,
            {"issue": {"number": 34, "branch": branch}},
        )
        self.pc.reconcile_issue_branch.assert_called_once_with(34, branch)

    def test_handoff_recovery_rejects_changed_claim_checkpoint_or_pr_ownership(self):
        parked, remote = self.handoff_parked_issue()
        replacement = SimpleNamespace(record=parked.record, oid="newer-oid")
        self.claims[parked.record.resource] = replacement
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertIsNone(shared_steps._confirmed_handoff_retry(self.ctx, parked, automatic=False))

        self.claims[parked.record.resource] = parked
        wrong_resource_state = SimpleNamespace(
            claim_snapshot=parked,
            manifest={"workflow_state": {"issue": {"number": 99}}},
        )
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=wrong_resource_state):
            self.assertIsNone(shared_steps._confirmed_handoff_retry(self.ctx, parked, automatic=False))

        pr_resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, 6)
        self.claims[pr_resource] = SimpleNamespace(
            record=SimpleNamespace(
                lifecycle=ClaimLifecycle.WORKING,
                pending_effect={"kind": "github-timeline"},
                handoff_status=None,
            )
        )
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertIsNone(shared_steps._confirmed_handoff_retry(self.ctx, parked, automatic=False))

    def test_explicit_issue_retry_respects_blocked_labels_and_stop(self):
        self.explicit_parked_issue()
        self.pc.gh_json.return_value["labels"] = [{"name": "blocked"}]
        self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "error")
        self.assertIn("blocked label", self.ctx.why)
        self.authority.read.assert_not_called()
        self.authority.acquire.assert_not_called()

        self.pc.gh_json.reset_mock()
        self.ctx.pc.STOPFILE.touch()
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "error")
        self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "error")
        self.pc.gh_json.assert_not_called()
        self.authority.read.assert_not_called()
        self.authority.acquire.assert_not_called()

    def test_stop_at_claim_boundary_keeps_existing_pr_error_route(self):
        self.pc.DRY = False
        self.ctx.external_entry = "run"
        self.ctx.shared.selected = {"kind": "pr", "number": 12, "requested": True}
        self.ctx.pc.STOPFILE.touch()

        self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "error")
        self.authority.acquire.assert_not_called()

    def test_simultaneous_auto_selectors_scan_past_claimed_prs(self):
        self.add_pr(1, "low")
        self.add_pr(2, "high")
        self.add_pr(3, "low")
        self.pc.NO_BUILD.touch()
        workers = [
            SimpleNamespace(
                pc=self.pc,
                shared=SimpleNamespace(**vars(self.ctx.shared)),
                external_entry="auto",
                external_context={},
                node="shared_select",
            )
            for _ in range(3)
        ]
        choices = [shared_steps._choose(worker) for worker in workers]
        self.assertEqual([choice["number"] for choice in choices], [2, 2, 2])

        claimed = []
        for worker, choice in zip(workers, choices):
            with patch.object(shared_steps, "_register_environment"), patch.object(
                shared_steps, "_choose", return_value=choice
            ):
                self.assertEqual(shared_steps.shared_select(worker, {}), "pr")
            number = worker.shared.selected["number"]
            self.assertNotIn(number, claimed)
            claimed.append(number)
            self.occupy(ResourceKind.PR, number)

        self.assertEqual(claimed, [2, 1, 3])

    def test_auto_worker_claim_loss_continues_to_next_ranked_pr(self):
        self.add_pr(1, "low")
        self.add_pr(2, "high")
        self.add_pr(3, "low")
        self.pc.NO_BUILD.touch()
        self.pc.DRY = False
        workers = [
            SimpleNamespace(
                pc=self.pc,
                shared=SimpleNamespace(**vars(self.ctx.shared)),
                external_entry="auto",
                external_context={},
                node="shared_select",
            )
            for _ in range(3)
        ]
        choices = [shared_steps._choose(worker) for worker in workers]
        self.assertEqual([choice["number"] for choice in choices], [2, 2, 2])
        for worker, choice in zip(workers, choices):
            with patch.object(shared_steps, "_register_environment"), patch.object(
                shared_steps, "_choose", return_value=choice
            ):
                self.assertEqual(shared_steps.shared_select(worker, {}), "pr")

        attempts = []
        outcomes = iter(("acquired", "unavailable", "acquired"))

        def acquire(_ctx, kind, number):
            attempts.append((kind, number))
            return next(outcomes)

        with patch.object(shared_steps, "_acquire", side_effect=acquire):
            self.assertEqual(shared_steps.shared_claim(workers[0], {}), "pr_acquired")
            self.assertEqual(shared_steps.shared_claim(workers[1], {}), "pr_acquired")

        self.assertEqual(attempts, [("pr", 2), ("pr", 2), ("pr", 1)])
        self.assertEqual(workers[1].shared.selected["number"], 1)

    def test_successful_claim_fallback_does_not_log_lost_claim(self):
        self.add_pr(1, "low")
        self.add_pr(2, "high")
        self.add_pr(3, "low")
        self.pc.NO_BUILD.touch()
        self.pc.DRY = False
        workers = [
            SimpleNamespace(
                pc=self.pc,
                shared=SimpleNamespace(**vars(self.ctx.shared)),
                external_entry="auto",
                external_context={},
                node="shared_select",
            )
            for _ in range(3)
        ]
        choices = [shared_steps._choose(worker) for worker in workers]
        for worker, choice in zip(workers, choices):
            with patch.object(shared_steps, "_register_environment"), patch.object(
                shared_steps, "_choose", return_value=choice
            ):
                self.assertEqual(shared_steps.shared_select(worker, {}), "pr")

        logs = []
        self.pc.log = logs.append
        self.pc.pr_info = lambda number, fresh=True: {
            "state": "OPEN",
            "author": {"login": "worker"},
            "baseRefName": "main",
            "isCrossRepository": False,
            "headRefName": f"branch-{number}",
        }

        def snapshot(resource, generation):
            return SimpleNamespace(
                record=SimpleNamespace(resource=resource, generation=generation), oid=None
            )

        def acquire(resource, _env, _run, **_kwargs):
            if resource.number == 2:
                raise RuntimeError("atomic claim conflict")
            return snapshot(resource, "ours")

        def read_claim(resource):
            return snapshot(resource, "other") if resource.number == 2 else None

        self.authority.acquire.side_effect = acquire
        self.authority.read.side_effect = read_claim

        with patch.object(shared_steps, "_run_identity", return_value=("env", "run")):
            self.assertEqual(shared_steps.shared_claim(workers[1], {}), "pr_acquired")
        shared_steps.finish(workers[1], "READY", {"means": "ready"})
        self.assertFalse(any("claimed by another worker" in line for line in logs))

    def test_auto_selector_keeps_claim_read_errors_on_fallback(self):
        self.add_pr(1, "low")
        self.add_pr(2, "low")
        self.pc.NO_BUILD.touch()
        reads = {}

        def read_claim(resource):
            number = resource.number
            reads[number] = reads.get(number, 0) + 1
            if number == 1 and reads[number] == 2:
                return SimpleNamespace(record=SimpleNamespace(
                    lifecycle=ClaimLifecycle.WORKING, pending_effect=None, linked_resources=()
                ))
            if number == 2:
                raise OSError("claim store unavailable")
            return None

        self.authority.read.side_effect = read_claim
        with patch.object(shared_steps, "_register_environment"):
            selected = shared_steps.shared_select(self.ctx, {})

        self.assertEqual(selected, "error")
        self.assertEqual(reads, {1: 2, 2: 1})
        self.assertIn("cannot read shared pr ownership", self.ctx.why)

    def test_pause_at_claim_boundary_retries_selection_and_finds_pr(self):
        self.add_pr(12, "low")
        self.add_issue(2, "ready", "high")
        with patch.object(shared_steps, "_register_environment"):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "issue")
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "picked")
        self.pc.NO_BUILD.touch()
        self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "retry_selection")
        with patch.object(shared_steps, "_register_environment"):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "pr")
        self.assertEqual(shared_steps.shared_candidate_reconcile(self.ctx, {}), "ready")
        self.assertEqual(self.ctx.shared.pr_number, 12)
        self.authority.acquire.assert_not_called()

    def test_hidden_pr_link_and_operator_labels_exclude_issue_before_claim(self):
        self.add_pr(44, links=[5])
        self.prs[0]["baseRefName"] = "other"
        self.add_issue(4, "ready", "blocked")
        self.add_issue(5, "ready")
        self.add_issue(6, "bug")
        self.add_issue(7, "ready")
        self.assertEqual(shared_steps._choose(self.ctx)["number"], 7)

    def test_claimed_working_issue_enters_recovery_after_missed_beats(self):
        key = self.occupy(ResourceKind.ISSUE, 34)
        obs = SimpleNamespace(stale=True)
        self.authority.observe_staleness.return_value = obs
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "branch": "fix/issue-34"}
        self.assertEqual(shared_steps._route_candidate(self.ctx, "issue", 34), "stale")
        self.assertIs(self.ctx.shared.stale_observation, obs)
        self.assertEqual(self.ctx.shared.selected["branch"], "fix/issue-34")
        self.assertEqual(shared_steps.shared_claim(self.ctx, {}), "stale")
        self.authority.observe_staleness.assert_called_once_with(key)
        self.authority.acquire.assert_not_called()

    def test_unavailable_runner_leaves_issue_for_another_host(self):
        self.add_issue(34, "ready")
        self.pc.DRY = False
        self.pc.shared_validate_runner = Mock(side_effect=RuntimeError("container image missing"))
        self.pc.log = Mock()
        with patch.object(shared_steps, "_register_environment"):
            self.assertEqual(shared_steps.shared_select(self.ctx, {}), "error")
        self.assertIn("container image missing", self.ctx.why)
        self.authority.acquire.assert_not_called()
        self.authority.takeover.assert_not_called()

    def test_incompatible_checkpoint_skips_issue_and_preserves_its_owner(self):
        from unittest.mock import patch

        from shared_checkpoint import CheckpointIntegrityError
        key = self.occupy(ResourceKind.ISSUE, 34)
        claim = self.claims[key]
        claim.record.resource = key
        claim.record.checkpoint_oid = "a" * 40
        claim.record.generation = "first-generation"
        self.pc.log = Mock()
        self.ctx.shared.selected = {"kind": "issue", "number": 34}
        self.ctx.pc.STOPFILE = self.root / "STOP"
        self.ctx.pc.WORK = self.root
        self.ctx.shared.stale_observation = SimpleNamespace(stale=True, generation="first-generation")
        self.authority.observe_staleness.return_value = self.ctx.shared.stale_observation
        with patch.object(shared_steps, "_read_remote_checkpoint",
                          side_effect=CheckpointIntegrityError("checkpoint configuration version does not match")):
            picked = shared_steps._first_available(self.ctx, "issue", [{"number": 34}, {"number": 35}])
            self.assertEqual(picked["number"], 35)
            self.assertEqual(shared_steps.shared_recover(self.ctx, {}), "unsafe_or_unavailable")
        self.assertIn("configuration version", self.ctx.why)
        self.authority.takeover.assert_not_called()

    def test_checkpoint_configuration_mismatch_is_saved_for_status(self):
        from unittest.mock import patch

        from shared_checkpoint import CheckpointConfigurationMismatch

        key = self.occupy(ResourceKind.ISSUE, 34)
        claim = self.claims[key]
        claim.record.resource = key
        claim.record.checkpoint_oid = "a" * 40
        self.pc.log = Mock()
        self.pc.issue_set = Mock()
        with patch.object(
            shared_steps,
            "_read_remote_checkpoint",
            side_effect=CheckpointConfigurationMismatch(
                "checkpoint configuration version does not match"
            ),
        ):
            self.assertFalse(shared_steps._can_restore_claim(self.ctx, claim))

        self.assertIn("issue #34", self.ctx.why)
        self.pc.issue_set.assert_called_once_with(34, why=self.ctx.why)

    def test_issue_wake_saves_checkpoint_configuration_mismatch_for_status(self):
        from shared_checkpoint import CheckpointConfigurationMismatch

        parked = self.explicit_parked_issue()
        self.pc.WORK = self.root
        state_path = self.root / "issues" / "34" / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text(
            json.dumps({"why": "BUILD-FAILED: previous build failed"}),
            encoding="utf-8",
        )

        def issue_set(_number, **fields):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state.update(fields)
            state_path.write_text(json.dumps(state), encoding="utf-8")

        self.pc.issue_set = issue_set
        self.pc.log = Mock()
        with patch.object(
            shared_steps,
            "_read_remote_checkpoint",
            side_effect=CheckpointConfigurationMismatch(
                "checkpoint configuration version does not match"
            ),
        ):
            self.assertEqual(
                shared_steps._wake_satisfied(
                    self.ctx, self.ctx.shared.selected, parked
                ),
                (True, False),
            )

        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertIn(
            "checkpoint configuration version does not match",
            saved.get("why", ""),
        )

    def test_explicit_handoff_retry_saves_checkpoint_configuration_mismatch(self):
        from shared_checkpoint import CheckpointConfigurationMismatch

        self.handoff_parked_issue()
        self.ctx.external_entry = "issue"
        self.ctx.external_context = {"requested_issue": 34}
        self.ctx.shared.selected = {"kind": "issue", "number": 34, "requested": True}
        self.pc.WORK = self.root
        state_path = self.root / "issues" / "34" / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text("{}", encoding="utf-8")

        def issue_set(_number, **fields):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state.update(fields)
            state_path.write_text(json.dumps(state), encoding="utf-8")

        self.pc.issue_set = issue_set
        with patch.object(
            shared_steps,
            "_read_remote_checkpoint",
            side_effect=CheckpointConfigurationMismatch(
                "checkpoint configuration version does not match"
            ),
        ):
            self.assertEqual(shared_steps.shared_pick_issue(self.ctx, {}), "unresolved")

        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertIn(
            "checkpoint configuration version does not match",
            saved.get("why", ""),
        )

    def test_checkpoint_configuration_warning_clears_after_restore_succeeds(self):
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.ISSUE, 34)
        claim = SimpleNamespace(
            record=SimpleNamespace(resource=resource, checkpoint_oid="a" * 40),
            oid="claim-oid",
        )
        self.pc.WORK = self.root
        state_path = self.root / "issues" / "34" / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text(
            json.dumps({
                "why": "cannot resume issue #34: checkpoint configuration version does not match"
            }),
            encoding="utf-8",
        )

        def issue_set(number, **fields):
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            saved.update(fields)
            state_path.write_text(json.dumps(saved), encoding="utf-8")

        self.pc.issue_set = issue_set
        self.pc.log = Mock()
        remote = SimpleNamespace(claim_snapshot=SimpleNamespace(oid=claim.oid))
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertTrue(shared_steps._can_restore_claim(self.ctx, claim))

        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["why"], "")

    def test_resting_pr_checkpoint_configuration_mismatch_is_saved_for_status(self):
        from shared_checkpoint import CheckpointConfigurationMismatch

        number = 472
        head = "a" * 40
        self.add_resting_pr(number, head, head, 9_999_999_999)
        self.pc.WORK = self.root
        self.pc.log = Mock()
        state_path = self.root / "prs" / str(number) / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text(json.dumps({"why": ""}), encoding="utf-8")

        def set_state(_number, **fields):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state.update(fields)
            state_path.write_text(json.dumps(state), encoding="utf-8")

        self.pc.set_state = set_state
        mismatch = CheckpointConfigurationMismatch(
            "checkpoint configuration version does not match"
        )
        with patch.object(shared_steps, "_read_remote_checkpoint", side_effect=mismatch):
            self.assertIsNone(shared_steps._first_available(self.ctx, "pr", [{"number": number}]))

        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertIn("checkpoint configuration version does not match", saved["why"])

    def test_resting_pr_checkpoint_warning_clears_after_validation(self):
        number = 473
        head = "b" * 40
        self.add_resting_pr(number, head, head, 9_999_999_999)
        self.pc.WORK = self.root
        state_path = self.root / "prs" / str(number) / "STATE.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_text(
            json.dumps({"why": "cannot resume PR #473: checkpoint configuration version does not match"}),
            encoding="utf-8",
        )

        def set_state(_number, **fields):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state.update(fields)
            state_path.write_text(json.dumps(state), encoding="utf-8")

        self.pc.set_state = set_state
        resource = ResourceIdentity(self.pc.REPO, ResourceKind.PR, number)
        parked = self.claims[resource]
        remote = SimpleNamespace(
            claim_snapshot=parked,
            manifest={
                "workflow_state": {
                    "saved_state": {
                        "status": "RESTING",
                        "head": head,
                        "rest_until": 9_999_999_999,
                    }
                }
            },
        )
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(
                shared_steps._wake_satisfied(
                    self.ctx, {"kind": "pr", "number": number, "requested": False}, parked
                ),
                (True, False),
            )

        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["why"], "")

    def test_settled_pr_preempts_new_issue_even_when_issue_has_higher_priority(self):
        self.add_pr(81, "low")
        pr = self.prs[0]
        pr.update(headRefOid="h81", state="OPEN", closingIssuesReferences=[])
        self.pc.state_path(81).write_text(
            json.dumps({"status": "WAITING-CI", "ci_wait": "review", "ci_settled": "h81"}),
            encoding="utf-8",
        )
        self.add_issue(90, "ready", "high")

        selected = shared_steps._choose(self.ctx)

        self.assertEqual(selected["kind"], "pr")
        self.assertEqual(selected["number"], 81)

    def test_later_settled_pr_preempts_urgent_issue(self):
        self.add_pr(80, "low")
        self.prs[0].update(headRefOid="h80", state="OPEN", closingIssuesReferences=[])
        self.add_pr(81, "low")
        self.prs[1].update(headRefOid="h81", state="OPEN", closingIssuesReferences=[])
        self.pc.state_path(81).write_text(
            json.dumps({"status": "WAITING-CI", "ci_wait": "review", "ci_settled": "h81"}),
            encoding="utf-8",
        )
        self.add_issue(90, "ready", "high")

        selected = shared_steps._choose(self.ctx)

        self.assertEqual(selected["kind"], "pr")
        self.assertEqual(selected["number"], 81)


if __name__ == "__main__":
    unittest.main()
