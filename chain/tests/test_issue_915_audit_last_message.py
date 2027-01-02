"""A complete audit FAIL in the last assistant message is recovered only for the exact head."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
HEAD = "a" * 40
OTHER_HEAD = "c" * 40
BASE = "b" * 40
OTHER_BASE = "d" * 40
PR = 915
ACCEPT_ITEMS = ["exact-head recovery"]


def assistant(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def complete_fail(head=HEAD):
    return (f"FAIL\nhead {head}\nbase {BASE}\nAccepts:\n"
            "- exact-head recovery - met by bin/pr-chain:3743 - proven by chain/tests/test_issue_915_audit_last_message.py\n"
            "Optional check decisions:\nnone\n"
            "Commands:\n- python -B chain/tests/test_issue_915_audit_last_message.py — Ran 20 tests / OK\n"
            "Not read: none\nFindings:\n- P1 bin/pr-chain:4232 - audit failure is lost - verdict file is missing - focused audit\n"
            "Follow-up: none\nVERDICT: FAIL")


class AuditLastMessage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="issue915-audit-")
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        env = patch.dict(os.environ, {
            "PR_CHAIN_CONFIG": fixture_config.path(),
            "KIT_WORK": str(self.root / "work"),
            "PR_CHAIN_WT_ROOT": str(self.root / "worktrees"),
        })
        env.start()
        self.addCleanup(env.stop)
        source = ROOT / "bin/pr-chain"
        loader = importlib.machinery.SourceFileLoader("pc_issue_915", str(source))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(self.pc)
        pc = self.pc
        pc.WORK = self.root / "work"
        pc.WORK.mkdir(parents=True, exist_ok=True)
        pc.DRY = False
        pc.DRIFT_TRIES = 1
        pc.pr_info = lambda _pr: {"state": "OPEN", "isCrossRepository": False, "headRefName": "topic",
                                  "headRefOid": HEAD, "title": "fixture", "body": "",
                                  "author": {"login": "owner"}, "files": [], "closingIssuesReferences": []}
        pc.branch_head = lambda _info: HEAD
        pc.fetch = lambda _info: BASE
        pc.needs_main = lambda _head, _main: False
        pc.contains_main = lambda _head, _main: True
        pc.make_wt = lambda wt, _head: pathlib.Path(wt).mkdir(parents=True, exist_ok=True)
        pc.read_only_worktree_changed = lambda _wt, _head: False
        pc.drop_wt = lambda _wt: None
        pc.write_readonly_proof = lambda *_args: None
        pc.public_pr_body = lambda _info: ""
        pc.issues_text = lambda _info: "No linked issues."
        pc.write_open_issues = lambda _directory: None
        pc.ci_evidence = lambda _head, include_attention=False: ("No CI evidence.", [])
        pc.ledger = lambda **_row: None
        self.logs = []
        pc.log = self.logs.append

    def audit(self, messages, accept_items=None, accept_bullets=True, plain_text=False):
        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            if accept_items is not None:
                accepts = pathlib.Path(outdir) / "probes" / "accept.md"
                accepts.parent.mkdir(parents=True, exist_ok=True)
                prefix = "- " if accept_bullets else ""
                accepts.write_text("".join(f"{prefix}{item}\n" for item in accept_items), encoding="utf-8")
            output = pathlib.Path(outdir) / "out.jsonl"
            content = "\n".join(messages) if plain_text else "".join(
                json.dumps(record) + "\n" for record in messages)
            output.write_text(content, encoding="utf-8")
            return {"rc": 0}

        self.pc.run_agent = run_agent
        audit_args = SimpleNamespace(gate_model="auditor", no_post=True)
        return self.pc.audit_current(PR, audit_args, "1a1", HEAD)

    def test_complete_fail_in_last_message_is_saved_and_logged(self):
        text = complete_fail()
        result, verdict_path, head = self.audit(
            [assistant("I finished checking the files."), assistant(text)], accept_items=ACCEPT_ITEMS)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), text)
        self.assertTrue(any("out.jsonl" in line for line in self.logs), self.logs)

    def test_complete_fail_recovers_with_plain_accept_items(self):
        text = complete_fail()
        result, verdict_path, head = self.audit(
            [assistant(text)], accept_items=ACCEPT_ITEMS, accept_bullets=False)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), text)

    def test_complete_fail_in_last_message_survives_optional_check_retry(self):
        self.pc.ci_evidence = lambda *_args, **_kwargs: (
            "red", [{"name": "optional-check", "state": "red"}])
        text = complete_fail().replace(
            "Optional check decisions:\nnone\n",
            "Optional check decisions:\n- `optional-check` — unrelated: it did not run on this change.\n",
        )
        result, verdict_path, head = self.audit([assistant(text)], accept_items=ACCEPT_ITEMS)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), text)

    def test_pass_in_last_message_stays_no_verdict(self):
        text = complete_fail().replace("FAIL", "PASS", 1).replace("VERDICT: FAIL", "VERDICT: PASS")
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_wrong_head_stays_no_verdict(self):
        result, verdict_path, _head = self.audit([assistant(complete_fail(OTHER_HEAD))])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_wrong_base_stays_no_verdict(self):
        text = complete_fail().replace(f"base {BASE}", f"base {OTHER_BASE}")
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_partial_fail_stays_no_verdict(self):
        text = f"FAIL\nhead {HEAD}\nFindings:\n- P1 bin/pr-chain:1 - incomplete - missing required lines"
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_fail_missing_required_sections_stays_no_verdict(self):
        text = (f"FAIL\nhead {HEAD}\nbase {BASE}\nFindings:\n"
                "- P1 bin/pr-chain:1 - incomplete - required sections are missing\n"
                "Follow-up: none\nVERDICT: FAIL")
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_missing_required_optional_check_decisions_stays_no_verdict(self):
        text = complete_fail().replace("Optional check decisions:\nnone\n", "")
        result, verdict_path, _head = self.audit([assistant(text)], accept_items=ACCEPT_ITEMS)
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_empty_required_sections_stay_no_verdict(self):
        text = (f"FAIL\nhead {HEAD}\nbase {BASE}\nAccepts:\nCommands:\nNot read:\nFindings:\n"
                "- P1 bin/pr-chain:1 - incomplete - evidence sections are empty\nFollow-up:\nVERDICT: FAIL")
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_nonempty_but_malformed_accepts_and_commands_stay_no_verdict(self):
        text = complete_fail()
        text = text.replace(
            "- exact-head recovery - met by bin/pr-chain:3743 - proven by chain/tests/test_issue_915_audit_last_message.py",
            "- unrelated filler",
        )
        text = text.replace(
            "- python -B chain/tests/test_issue_915_audit_last_message.py — Ran 20 tests / OK",
            "- ran something",
        )
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_missing_accept_item_stays_no_verdict(self):
        requested = [
            "exact-head recovery",
            "PASS recovery rejection",
            "wrong-head, wrong-base, partial, and copied report rejection",
            "recovery provenance logging",
            "accepted and rejected regression coverage",
        ]
        result, verdict_path, _head = self.audit([assistant(complete_fail())], accept_items=requested)
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_finding_without_trigger_and_command_stays_no_verdict(self):
        text = (f"FAIL\nhead {HEAD}\nbase {BASE}\nAccepts:\n- issue criteria checked\nCommands:\n"
                "- focused audit: completed\nNot read: none\nFindings:\n"
                "- P1 bin/pr-chain:1 - partial finding - some input\nFollow-up: none\nVERDICT: FAIL")
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_repeats_an_earlier_review_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-review" / "verdict.md"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(old_review, encoding="utf-8")
        result, verdict_path, _head = self.audit([assistant("Reviewing the earlier result."), assistant(old_review)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_repeats_an_earlier_transcript_without_verdict_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        result, verdict_path, _head = self.audit([assistant(old_review)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_edits_an_earlier_finding_line_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        copied = old_review.replace("bin/pr-chain:4232", "bin/pr-chain:4600")
        result, verdict_path, _head = self.audit([assistant(copied)], accept_items=ACCEPT_ITEMS)
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_substantially_rewords_an_earlier_finding_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-review" / "verdict.md"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(old_review, encoding="utf-8")
        rewritten = old_review.replace("audit failure is lost", "database corruption destroys every record")
        result, verdict_path, _head = self.audit([assistant(rewritten)], accept_items=ACCEPT_ITEMS)
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_fresh_fail_with_one_repeated_and_one_new_finding_is_recovered(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        new_finding = "- P2 bin/pr-chain:4444 - retry log is stale - second state observed - fresh audit"
        fresh_review = old_review.replace("Commands:\n- focused audit", "Commands:\n- refreshed retry audit").replace(
            "Follow-up: none", new_finding + "\nFollow-up: none")
        result, verdict_path, head = self.audit([assistant(fresh_review)], accept_items=ACCEPT_ITEMS)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), fresh_review)

    def test_fresh_finding_in_same_file_at_another_line_is_recovered(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        fresh_review = old_review.replace(
            "bin/pr-chain:4232 - audit failure is lost",
            "bin/pr-chain:4600 - retry status is overwritten",
        )
        result, verdict_path, head = self.audit([assistant(fresh_review)], accept_items=ACCEPT_ITEMS)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), fresh_review)

    def test_fresh_distinct_finding_at_same_location_is_recovered(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        old_finding = "- P1 bin/pr-chain:4232 - audit failure is lost - verdict file is missing - focused audit"
        new_finding = "- P2 bin/pr-chain:4232 - retry counter is stale - optional check timed out twice - rerun the workflow"
        fresh_review = old_review.replace(old_finding, new_finding)
        result, verdict_path, head = self.audit([assistant(fresh_review)], accept_items=ACCEPT_ITEMS)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), fresh_review)

    def test_message_that_edits_commands_in_an_earlier_transcript_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        current_review = old_review.replace("- focused audit\nNot read", "- refreshed audit\nNot read")
        result, verdict_path, _head = self.audit([assistant(current_review)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_edits_a_finding_in_an_earlier_transcript_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        current_review = old_review.replace("audit failure is lost", "audit failure was misplaced")
        result, verdict_path, _head = self.audit([assistant(current_review)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_updates_base_in_an_earlier_transcript_stays_no_verdict(self):
        old_review = complete_fail().replace(f"base {BASE}", f"base {OTHER_BASE}")
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "out.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(assistant(old_review)) + "\n", encoding="utf-8")
        current_review = old_review.replace(f"base {OTHER_BASE}", f"base {BASE}")
        result, verdict_path, _head = self.audit([assistant(current_review)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_updates_base_in_an_earlier_verdict_stays_no_verdict(self):
        old_review = complete_fail().replace(f"base {BASE}", f"base {OTHER_BASE}")
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-gate.old" / "verdict.md"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(old_review, encoding="utf-8")
        current_review = old_review.replace(f"base {OTHER_BASE}", f"base {BASE}")
        result, verdict_path, _head = self.audit([assistant(current_review)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_message_that_indents_an_earlier_review_stays_no_verdict(self):
        old_review = complete_fail()
        earlier = self.pc.WORK / "prs" / str(PR) / "r1-review" / "verdict.md"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(old_review, encoding="utf-8")
        quote = "\n".join("    " + line for line in old_review.splitlines())
        text = old_review.replace("Follow-up: none\nVERDICT: FAIL",
                                  "Previous review:\n" + quote + "\nFollow-up: none\nVERDICT: FAIL")
        result, verdict_path, _head = self.audit([assistant(text)])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_last_assistant_message_without_text_does_not_reuse_an_earlier_fail(self):
        tool_call = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}}
        result, verdict_path, _head = self.audit([assistant(complete_fail()), tool_call])
        self.assertIsNone(result)
        self.assertFalse(verdict_path.exists())

    def test_truncated_last_assistant_record_does_not_reuse_an_earlier_fail(self):
        outdir = self.root / "truncated-transcript"
        outdir.mkdir()
        transcript = json.dumps(assistant(complete_fail())) + '\n{"type":"assistant","message":{"content":'
        (outdir / "out.jsonl").write_text(transcript, encoding="utf-8")
        recovered = self.pc.audit_fail_from_last_message(outdir, PR, HEAD, BASE)
        self.assertIsNone(recovered)

    def test_plain_text_complete_fail_is_recovered(self):
        outdir = self.root / "plain-text"
        outdir.mkdir()
        text = complete_fail()
        (outdir / "out.jsonl").write_text(text, encoding="utf-8")
        self.assertEqual(self.pc.audit_fail_from_last_message(outdir, PR, HEAD, BASE), text)

    def test_plain_text_complete_fail_with_json_line_is_recovered(self):
        text = complete_fail().replace("Not read: none", "Not read: none\n{}")
        result, verdict_path, head = self.audit(
            [text], accept_items=ACCEPT_ITEMS, plain_text=True)
        self.assertEqual((result, head), ("FAIL", HEAD))
        self.assertEqual(verdict_path.read_text(encoding="utf-8").strip(), text)


if __name__ == "__main__":
    unittest.main()
