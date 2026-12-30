"""The steward's type-label pass is safe, visible, and bounded."""
import importlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def chain_module(name):
    chain = str(ROOT / "chain")
    if chain not in sys.path:
        sys.path.insert(0, chain)
    return importlib.import_module(name)


config = chain_module("config")


def steward_module():
    return chain_module("steward")


def issue(number, title, labels=None, author="chain-bot"):
    return {
        "number": number,
        "state": "OPEN",
        "title": title,
        "labels": [{"name": name} for name in labels or []],
        "comments": [],
        "author": {"login": author},
    }


class FakeGitHub:
    def __init__(self, issues=None, prs=None, labels=None):
        self.issues = issues or []
        self.prs = prs or []
        self.labels = labels or {"bug", "enhancement", "documentation"}
        self.calls = []
        self.writes = []

    def run(self, args, **_kwargs):
        args = list(map(str, args))
        self.calls.append(args)
        if args[:2] == ["label", "list"]:
            return self.completed([{"name": name} for name in sorted(self.labels)])
        if args[:2] == ["issue", "list"]:
            return self.completed(self.issues)
        if args[:2] == ["pr", "list"]:
            return self.completed(self.prs)
        if args[1:2] == ["view"]:
            kind, number = args[0], int(args[2])
            row = next(row for row in self.rows(kind) if row["number"] == number)
            return self.completed(row)
        if args[1:2] == ["edit"]:
            kind, number = args[0], int(args[2])
            label_option = next((arg for arg in args if arg.startswith("--add-label=")), None)
            label = (
                label_option.partition("=")[2]
                if label_option is not None
                else args[args.index("--add-label") + 1]
            )
            row = next(row for row in self.rows(kind) if row["number"] == number)
            if label not in {entry["name"] for entry in row["labels"]}:
                row["labels"].append({"name": label})
            self.writes.append(("label", kind, number, label))
            return self.completed(None)
        if args[1:2] == ["comment"]:
            kind, number = args[0], int(args[2])
            body = args[args.index("--body") + 1]
            row = next(row for row in self.rows(kind) if row["number"] == number)
            row.setdefault("comments", []).append(
                {"author": {"login": "chain-bot"}, "body": body}
            )
            self.writes.append(("comment", kind, number))
            return self.completed(None)
        raise AssertionError(f"unexpected gh command: {args}")

    def rows(self, kind):
        return self.issues if kind == "issue" else self.prs

    @staticmethod
    def completed(value):
        return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")


class StewardLabelsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.cfg = self.config()

    def config(self, mode="report", write_cap=10):
        cfg = config.Cfg()
        cfg.load(
            {
                "repo": {"slug": "sample/repo"},
                "accounts": {"authors": ["chain-bot"]},
                "labels": {"blocked": ["status/blocked"]},
                "steward": {
                    "jobs": {"type_labels": mode},
                    "max_writes_per_pass": write_cap,
                },
            },
            env={},
            near=ROOT,
            fallback=ROOT,
        )
        return cfg

    def run_pass(self, gh, *, mode="report", write_cap=10, claimed=(), dry_run=False, work=None,
                 local_claimed=(), excluded=()):
        rows = []
        module = steward_module()
        with patch.object(module.github, "login_for", return_value="chain-bot"):
            result = module.run(
                self.config(mode, write_cap),
                work or self.work,
                ledger=lambda **row: rows.append(row),
                dry_run=dry_run,
                runner=gh.run,
                claim_reader=lambda kind, number: (kind, number) in claimed,
                local_claim_reader=lambda kind, number: (kind, number) in local_claimed,
                exclusion_reader=lambda _kind, item: item["number"] in excluded,
            )
        return result, rows

    def test_cli_registers_the_steward_pass_and_dry_run_flag(self):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin" / "pr-chain"), "steward", "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--dry-run", result.stdout)

    def test_prefix_map_classifies_fix_feat_scope_and_docs(self):
        gh = FakeGitHub(
            issues=[
                issue(1, "fix: correct the parser"),
                issue(2, "feat(ui): add a view"),
                issue(3, "docs: explain setup"),
                issue(13, "FIX(core): réparer l'aperçu"),
            ]
        )
        _result, rows = self.run_pass(gh)
        self.assertEqual(
            {row["item"]: row["label"] for row in rows if row.get("status") == "report"},
            {
                "issue#1": "bug",
                "issue#2": "enhancement",
                "issue#3": "documentation",
                "issue#13": "bug",
            },
        )
        self.assertEqual(gh.writes, [])

    def test_unicode_casefold_lookalike_does_not_map_ascii_prefix(self):
        gh = FakeGitHub(issues=[issue(34, "fıx: Unicode title")])
        result, _rows = self.run_pass(gh, mode="act")
        self.assertEqual(gh.writes, [], "Unicode lookalike prefix caused writes")
        self.assertEqual(result["items"], [])

        module = steward_module()
        lookalikes = (
            ("fİx: Unicode title", {"fix": "bug"}),
            ("docſ: Unicode title", {"docs": "documentation"}),
            ("worK: Unicode title", {"work": "work"}),
        )
        for title, mapping in lookalikes:
            with self.subTest(title=title):
                self.assertEqual(module._prefix_for(title, mapping), (None, None))

    def test_dash_prefixed_type_label_is_applied(self):
        label = "--priority"
        gh = FakeGitHub(issues=[issue(33, "fix: dash-prefixed label")], labels={label})
        cfg = config.Cfg()
        cfg.load(
            {
                "repo": {"slug": "sample/repo"},
                "accounts": {"authors": ["chain-bot"]},
                "steward": {
                    "jobs": {"type_labels": "act"},
                    "labels": {"types": {"fix": label}},
                },
            },
            env={},
            near=ROOT,
            fallback=ROOT,
        )
        module = steward_module()
        with patch.object(module.github, "login_for", return_value="chain-bot"):
            result = module.run(
                cfg,
                self.work,
                ledger=lambda **_row: None,
                runner=gh.run,
                claim_reader=lambda *_: False,
                local_claim_reader=lambda *_: False,
                exclusion_reader=lambda *_: False,
            )

        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual(gh.writes, [("comment", "issue", 33), ("label", "issue", 33, label)])
        label_call = next(call for call in gh.calls if call[:2] == ["issue", "edit"])
        self.assertIn("--add-label=--priority", label_call)

    def test_item_with_any_type_label_is_left_untouched(self):
        gh = FakeGitHub(issues=[issue(4, "fix: already classified", ["enhancement"])])
        result, _rows = self.run_pass(gh, mode="act")
        self.assertEqual(gh.writes, [])
        self.assertEqual(result["items"][0]["status"], "skip_type_label")

    def test_missing_repository_label_is_left_untouched(self):
        gh = FakeGitHub(issues=[issue(5, "feat: add search")], labels={"bug"})
        result, _rows = self.run_pass(gh, mode="act")
        self.assertEqual(gh.writes, [])
        self.assertEqual(result["items"][0]["status"], "skip_missing_label")

    def test_non_string_author_login_does_not_match_allowed_author(self):
        item = issue(32, "fix: reject malformed author")
        item["author"]["login"] = 123
        gh = FakeGitHub(issues=[item])
        cfg = self.config("act")
        cfg.authors = ("123",)

        with patch.object(steward_module().github, "login_for", return_value="chain-bot"):
            result = steward_module().run(
                cfg,
                self.work,
                runner=gh.run,
                claim_reader=lambda _kind, _number: False,
            )

        self.assertEqual(result["items"][0]["status"], "skip_author")
        self.assertEqual(gh.writes, [])

    def test_malformed_repository_label_name_fails_closed_before_writes(self):
        class MalformedRepositoryLabelsGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                args = list(map(str, args))
                if args[:2] == ["label", "list"]:
                    self.calls.append(args)
                    return self.completed([{"name": 123}])
                if args[1:2] == ["edit"]:
                    self.calls.append(args)
                    raise RuntimeError("target label does not exist")
                return super().run(args, **kwargs)

        cfg = self.config("act")
        cfg.steward["labels"]["types"] = {"fix": "123"}
        gh = MalformedRepositoryLabelsGitHub(issues=[issue(31, "fix: reject malformed labels")])

        with patch.object(steward_module().github, "login_for", return_value="chain-bot"):
            with self.assertRaisesRegex(RuntimeError, "invalid label list"):
                steward_module().run(
                    cfg,
                    self.work,
                    runner=gh.run,
                    claim_reader=lambda _kind, _number: False,
                )

        self.assertEqual(gh.writes, [])

    def test_missing_or_malformed_label_payload_is_left_untouched(self):
        class LabelWriteRecordingGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                args = list(map(str, args))
                if args[1:2] == ["edit"]:
                    self.calls.append(args)
                    self.writes.append(("label", args[0], int(args[2])))
                    return self.completed(None)
                return super().run(args, **kwargs)

        missing = object()
        payloads = (missing, None, "bug", ["steward-hold"], [{"id": 1}])
        for bad_payload in payloads:
            with self.subTest(bad_payload=bad_payload):
                item = issue(28, "fix: unknown label payload")
                if bad_payload is missing:
                    item.pop("labels")
                else:
                    item["labels"] = bad_payload
                gh = LabelWriteRecordingGitHub(issues=[item])

                result, _rows = self.run_pass(gh, mode="act")

                self.assertEqual(gh.writes, [])
                self.assertEqual(result["items"][0]["status"], "skip_invalid_labels")

        class MissingFreshLabelsGitHub(LabelWriteRecordingGitHub):
            def run(self, args, **kwargs):
                response = super().run(args, **kwargs)
                if args[1:2] == ["view"]:
                    current = json.loads(response.stdout)
                    current.pop("labels")
                    return self.completed(current)
                return response

        gh = MissingFreshLabelsGitHub(issues=[issue(29, "fix: labels disappear on refresh")])
        result, _rows = self.run_pass(gh, mode="act")

        self.assertEqual(gh.writes, [])
        self.assertEqual(result["items"][0]["status"], "skip_invalid_labels")

    def test_live_shared_claim_and_hold_label_are_skipped(self):
        gh = FakeGitHub(
            issues=[issue(6, "fix: claimed"), issue(7, "fix: on hold", ["steward-hold"])]
        )
        result, _rows = self.run_pass(gh, mode="act", claimed={("issue", 6)})
        self.assertEqual(gh.writes, [])
        self.assertEqual(
            [item["status"] for item in result["items"]],
            ["skip_shared_claim", "skip_hold_label"],
        )

    def test_excluded_items_live_local_claims_and_unlisted_authors_are_skipped(self):
        gh = FakeGitHub(issues=[
            issue(16, "fix: excluded", author="chain-bot"),
            issue(17, "fix: local chain", author="chain-bot"),
            issue(18, "fix: outside author", author="outside-user"),
        ])
        result, _rows = self.run_pass(
            gh,
            mode="act",
            excluded={16},
            local_claimed={("issue", 17)},
        )
        self.assertEqual(
            [item["status"] for item in result["items"]],
            ["skip_excluded", "skip_local_claim", "skip_author"],
        )
        self.assertEqual(gh.writes, [])

    def test_write_cap_counts_label_and_comment_writes(self):
        gh = FakeGitHub(issues=[issue(8, "fix: first"), issue(9, "feat: second")])
        result, _rows = self.run_pass(gh, mode="act", write_cap=2)
        self.assertEqual(len(gh.writes), 2)
        self.assertEqual([write[0] for write in gh.writes], ["comment", "label"])
        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual(result["items"][1]["status"], "skip_write_cap")

    def test_existing_steward_comment_allows_one_remaining_write(self):
        marker = "<!-- pr-chain-steward:type_labels:issue:26 -->"
        item = issue(26, "fix: restore the missing label")
        item["comments"] = [{
            "author": {"login": "chain-bot"},
            "body": f"Steward identified `bug` from the `fix:` title prefix. {marker}",
        }]
        gh = FakeGitHub(issues=[item])

        result, _rows = self.run_pass(gh, mode="act", write_cap=1)

        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual(gh.writes, [("label", "issue", 26, "bug")])

    def test_malformed_comment_response_does_not_post_a_duplicate(self):
        marker = "<!-- pr-chain-steward:type_labels:issue:30 -->"
        item = issue(30, "fix: keep the existing explanation")
        item["comments"] = [{
            "author": {"login": "chain-bot"},
            "body": f"Steward identified `bug` from the `fix:` title prefix. {marker}",
        }]

        class NullCommentsGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                result = super().run(args, **kwargs)
                if args[1:2] == ["view"]:
                    current = json.loads(result.stdout)
                    current["comments"] = None
                    return self.completed(current)
                return result

        gh = NullCommentsGitHub(issues=[item])
        with self.assertRaisesRegex(RuntimeError, "comment list"):
            self.run_pass(gh, mode="act", write_cap=2)
        self.assertEqual(gh.writes, [])

    def test_empty_github_json_response_is_reported_as_invalid(self):
        class EmptyLabelResponseGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                if args[:2] == ["label", "list"]:
                    self.calls.append(list(map(str, args)))
                    return subprocess.CompletedProcess(["gh"], 0, "", "")
                return super().run(args, **kwargs)

        gh = EmptyLabelResponseGitHub()
        with self.assertRaisesRegex(RuntimeError, "invalid JSON"):
            self.run_pass(gh, mode="act")
        self.assertEqual(gh.writes, [])

    def test_unrelated_publisher_comment_marker_does_not_suppress_steward_comment(self):
        marker = "<!-- pr-chain-steward:type_labels:issue:27 -->"
        item = issue(27, "fix: retry after an unrelated comment")
        item["comments"] = [{
            "author": {"login": "chain-bot"},
            "body": f"Copied from the issue: {marker}",
        }]
        gh = FakeGitHub(issues=[item])

        result, _rows = self.run_pass(gh, mode="act")

        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual([write[0] for write in gh.writes], ["comment", "label"])

    def test_comment_failure_is_reconciled_before_label_is_applied(self):
        for accepted_before_error in (False, True):
            with self.subTest(accepted_before_error=accepted_before_error):
                gh = FakeGitHub(issues=[issue(20, "fix: reconcile the comment")])
                gh.issues[0]["comments"] = []
                original = gh.run
                fail_once = [True]

                def runner(args, *, _gh=gh, _original=original, _fail_once=fail_once,
                           _accepted_before_error=accepted_before_error, **kwargs):
                    if args[1:2] == ["comment"]:
                        body = args[args.index("--body") + 1]
                        if _fail_once and _fail_once.pop():
                            if _accepted_before_error:
                                _gh.issues[0]["comments"].append(
                                    {"author": {"login": "chain-bot"}, "body": body}
                                )
                            raise RuntimeError("ambiguous comment response")
                    return _original(args, **kwargs)

                gh.run = runner
                with self.assertRaisesRegex(RuntimeError, "ambiguous comment response"):
                    self.run_pass(gh, mode="act")

                result, _rows = self.run_pass(gh, mode="act")
                self.assertEqual(result["items"][0]["status"], "labeled")
                self.assertEqual(len(gh.issues[0]["comments"]), 1)
                self.assertEqual([write[0] for write in gh.writes].count("label"), 1)

    def test_untrusted_comment_marker_does_not_suppress_steward_comment(self):
        marker = "<!-- pr-chain-steward:type_labels:issue:23 -->"
        item = issue(23, "fix: explain the label")
        item["comments"] = [{"author": {"login": "outside-user"}, "body": f"quoted {marker}"}]
        gh = FakeGitHub(issues=[item])

        result, _rows = self.run_pass(gh, mode="act")

        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual([write[0] for write in gh.writes].count("comment"), 1)
        self.assertEqual([write[0] for write in gh.writes].count("label"), 1)

    def test_comment_reconciliation_uses_publisher_identity_not_item_authors(self):
        marker = "<!-- pr-chain-steward:type_labels:issue:24 -->"
        item = issue(24, "fix: retry with the publishing account", author="issue-owner")
        item["comments"] = [{
            "author": {"login": "chain-bot"},
            "body": f"Steward identified `bug` from the `fix:` title prefix. {marker}",
        }]
        gh = FakeGitHub(issues=[item])
        cfg = self.config("act")
        cfg.authors = ["issue-owner"]

        with patch.object(steward_module().github, "login_for", return_value="chain-bot"):
            result = steward_module().run(
                cfg,
                self.work,
                runner=gh.run,
                claim_reader=lambda _kind, _number: False,
            )

        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual([write[0] for write in gh.writes].count("comment"), 0)
        self.assertEqual([write[0] for write in gh.writes].count("label"), 1)

    def test_comment_reconciliation_uses_configured_app_publisher(self):
        marker = "<!-- pr-chain-steward:type_labels:issue:25 -->"
        item = issue(25, "fix: retry with the app publisher", author="issue-owner")
        item["comments"] = [{
            "author": {"login": "chain[bot]"},
            "body": f"Steward identified `bug` from the `fix:` title prefix. {marker}",
        }]
        gh = FakeGitHub(issues=[item])
        cfg = self.config("act")
        cfg.authors = ["issue-owner"]

        module = steward_module()
        with (
            patch.object(config, "SHARED_CONFIG", {"github": {"publisher_app_slug": "chain"}}),
            patch.object(module.github, "login_for", return_value="other-account"),
        ):
            result = module.run(
                cfg,
                self.work,
                runner=gh.run,
                claim_reader=lambda _kind, _number: False,
            )

        self.assertEqual(result["items"][0]["status"], "labeled")
        self.assertEqual([write[0] for write in gh.writes].count("comment"), 0)
        self.assertEqual([write[0] for write in gh.writes].count("label"), 1)

    def test_report_mode_records_preview_without_mutating_github(self):
        gh = FakeGitHub(issues=[issue(10, "docs: report only")])
        before = json.dumps(gh.issues, sort_keys=True)
        _result, rows = self.run_pass(gh, mode="report")
        self.assertEqual(json.dumps(gh.issues, sort_keys=True), before)
        self.assertEqual(gh.writes, [])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "report")
        self.assertEqual(rows[0]["stage"], "steward")
        self.assertEqual(rows[0]["role"], "steward")
        self.assertEqual(rows[0]["pr"], "i10")
        self.assertEqual(rows[0]["issue"], 10)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_report_passes_serialize_on_one_work_directory(self):
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        active = [0]
        peak = [0]

        class ConcurrentReportGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                if args[:2] == ["issue", "list"]:
                    with lock:
                        active[0] += 1
                        peak[0] = max(peak[0], active[0])
                    try:
                        barrier.wait(timeout=0.2)
                    except threading.BrokenBarrierError:
                        pass
                    finally:
                        with lock:
                            active[0] -= 1
                return super().run(args, **kwargs)

        gh = ConcurrentReportGitHub(issues=[issue(12, "docs: concurrent report")])
        errors = []

        def run_pass():
            try:
                steward_module().run(
                    self.config("report"),
                    self.work,
                    ledger=lambda **_row: None,
                    runner=gh.run,
                    claim_reader=lambda *_: False,
                    local_claim_reader=lambda *_: False,
                    exclusion_reader=lambda *_: False,
                )
            except (AssertionError, RuntimeError, ValueError) as exc:
                errors.append(exc)

        workers = [threading.Thread(target=run_pass) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=2)

        self.assertFalse(any(worker.is_alive() for worker in workers), "report pass did not finish")
        self.assertEqual(errors, [])
        self.assertEqual(peak[0], 1, f"two report passes ran concurrently; peak issue-list calls={peak[0]}")

    def test_dry_run_writes_no_github_or_local_state(self):
        gh = FakeGitHub(issues=[issue(11, "feat: preview")])
        work = self.root / "dry-work"
        rows = []
        steward_module().run(
            self.config("act"),
            work,
            ledger=lambda **row: rows.append(row),
            dry_run=True,
            runner=gh.run,
            claim_reader=lambda _kind, _number: False,
        )
        self.assertEqual(gh.writes, [])
        self.assertEqual(rows, [])
        self.assertFalse(work.exists())

    def test_dry_run_default_github_client_does_not_persist_rate_state(self):
        module = steward_module()
        state = self.root / "github-state"
        calls = []

        def spawn(argv, **_kwargs):
            args = list(map(str, argv[1:]))
            calls.append(args)
            if args[:2] == ["label", "list"]:
                value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
            elif args[:2] == ["issue", "list"]:
                value = [issue(35, "fix: default client preview")]
            elif args[:2] == ["pr", "list"]:
                value = []
            else:
                raise AssertionError(f"unexpected gh command: {args}")
            return subprocess.CompletedProcess(argv, 0, json.dumps(value), "")

        with (
            patch.dict(os.environ, {"PR_CHAIN_STATE_DIR": str(state)}),
            patch.object(module.github, "login_for", return_value="chain-bot"),
            patch.object(module.github, "_SPAWN", [spawn]),
        ):
            result = module.run(
                self.config("act"),
                self.root / "dry-work-default-client",
                ledger=lambda **_row: None,
                dry_run=True,
                claim_reader=lambda *_: False,
            )

        self.assertEqual(result["items"][0]["status"], "would_label")
        self.assertEqual(len(calls), 3)
        self.assertFalse(state.exists(), "dry-run persisted GitHub rate-guard state")

    def test_refused_verb_never_reaches_github(self):
        gh = FakeGitHub()
        with self.assertRaisesRegex(ValueError, "refused GitHub verb"):
            steward_module().run_gh("merge", ["pr", "merge", "12"], runner=gh.run)
        self.assertEqual(gh.calls, [])

    def test_repeating_a_pass_does_not_repeat_the_label_or_comment(self):
        gh = FakeGitHub(issues=[issue(14, "fix: repeat safely")])
        first, _rows = self.run_pass(gh, mode="act")
        second, _rows = self.run_pass(gh, mode="act")
        self.assertEqual(first["items"][0]["status"], "labeled")
        self.assertEqual(second["items"][0]["status"], "skip_type_label")
        self.assertEqual(len(gh.writes), 2)

    def test_act_skips_when_title_loses_its_prefix_before_fresh_view(self):
        class ChangingTitleGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                result = super().run(args, **kwargs)
                if args[:2] == ["issue", "list"]:
                    self.issues[0]["title"] = "no longer a conventional title"
                return result

        gh = ChangingTitleGitHub(issues=[issue(19, "fix: title changes")])
        result, rows = self.run_pass(gh, mode="act")
        self.assertEqual(result["items"][0]["status"], "skip_title_changed")
        self.assertEqual(gh.writes, [])
        self.assertEqual(rows[-1]["status"], "skip_title_changed")

    def test_act_skips_when_issue_closes_before_fresh_view(self):
        class ClosingIssueGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                result = super().run(args, **kwargs)
                if args[:2] == ["issue", "list"]:
                    self.issues[0]["state"] = "CLOSED"
                return result

        gh = ClosingIssueGitHub(issues=[issue(22, "fix: closed after listing")])
        result, rows = self.run_pass(gh, mode="act")
        self.assertEqual(result["items"][0]["status"], "skip_not_open")
        self.assertEqual(gh.writes, [])
        self.assertEqual(rows[-1]["status"], "skip_not_open")

    def test_two_concurrent_passes_do_not_duplicate_an_act(self):
        barrier = threading.Barrier(2)

        class RacingGitHub(FakeGitHub):
            def run(self, args, **kwargs):
                result = super().run(args, **kwargs)
                if args[1:2] == ["view"]:
                    try:
                        barrier.wait(timeout=0.2)
                    except threading.BrokenBarrierError:
                        pass
                return result

        gh = RacingGitHub(issues=[issue(15, "feat: one act")])
        errors = []

        def run_pass():
            try:
                steward_module().run(
                    self.config("act"),
                    self.work,
                    ledger=lambda **_row: None,
                    runner=gh.run,
                    claim_reader=lambda _kind, _number: False,
                )
            except (AssertionError, RuntimeError, ValueError) as exc:
                errors.append(exc)

        threads = [threading.Thread(target=run_pass) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)

        self.assertFalse(any(thread.is_alive() for thread in threads), "steward pass did not release its lock")
        self.assertEqual(errors, [])
        self.assertEqual(len(gh.writes), 2)


if __name__ == "__main__":
    unittest.main()
