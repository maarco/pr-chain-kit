"""#696: a UI fixer dispute must lead to a fresh UI review with its evidence."""
import fixture_config  # noqa: E402,I001,RUF100
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps  # noqa: E402,I001,RUF100


PR = 696
HEAD = "a" * 40
DISPUTE_EVIDENCE = "The browser proof failed before the app started because a package was missing."


class UIDisputeTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue696-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = str(self.root / "work")
        os.environ["PR_CHAIN_WT_ROOT"] = str(self.root / "wt")
        loader = importlib.machinery.SourceFileLoader("pc696", str(ROOT / "bin/pr-chain"))
        spec = importlib.util.spec_from_loader("pc696", loader)
        self.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(self.pc)
        self.pc.one_minute_load_per_core = lambda: 0.0
        self.pc.WORK = self.root / "work"
        self.pc.WT_ROOT = self.root / "wt"
        self.pc.WORK.mkdir(parents=True, exist_ok=True)
        self.pc.WT_ROOT.mkdir(parents=True, exist_ok=True)
        self.pc.DRY = False
        self.pc.UI_STACK = Path("ui-stack.py")
        self.pc.pr_info = lambda _pr: {
            "number": PR,
            "state": "OPEN",
            "title": "Fixture UI change",
            "body": "",
            "author": {"login": "owner"},
            "files": [{"path": "packages/web/frontend/src/App.tsx"}],
            "headRefName": "fix/issue-696",
            "closingIssuesReferences": [],
        }
        self.pc.fetch = lambda _info: "b" * 40
        self.pc.make_wt = lambda path, _head: path.mkdir(parents=True, exist_ok=True)
        self.pc.read_only_worktree_changed = lambda _worktree, _head: False
        self.pc.wt_for = lambda directory: self.root / "wt" / Path(directory).name
        self.pc.drop_wt = lambda _path: None
        self.pc.clean_stack = lambda _stack: None
        self.pc.term_shots = lambda *_args: "none"
        self.pc.term_cmd = lambda *_args: ""
        self.pc.ui_focus = lambda *_args: "Fixture focus"
        self.pc.issues_text = lambda _info: "No linked issues."
        self.pc.write_open_issues = lambda _directory: None
        self.pc.public_pr_body = lambda _info: "PR body"
        self.pc.pr_body_guidance = lambda _info, _directory: ""
        self.pc.src_path = lambda _worktree: "fixture/src"
        self.pc.screenshot_problems = lambda _shots: {}
        self.pc.ledger = lambda **_fields: None
        self.pc.log = lambda _message: None
        self.stack_calls = []

        def stack_sh(*args, **_kwargs):
            self.stack_calls.append(args[2])
            return types.SimpleNamespace(returncode=0, stdout="http://127.0.0.1:1234\n", stderr="")

        self.pc.sh = stack_sh
        self.agent_calls = []

        def run_agent(_role, _model, brief, _cwd, outdir, _pr):
            content = Path(brief).read_text(encoding="utf-8")
            self.agent_calls.append(content)
            (Path(outdir) / "ui-verdict.md").write_text(f"PASS\nhead {HEAD}\nSummary: fresh review\n", encoding="utf-8")
            return {"rc": 0, "secs": 1, "turns": 1, "cost": 0}

        self.pc.run_agent = run_agent
        self.pc.render = lambda _template, **values: values.get("FIXER_EVIDENCE", "")
        self.pc.fix = lambda *_args, **_kwargs: ("DISPUTE", DISPUTE_EVIDENCE)
        self.review_dir = self.pc.WORK / "prs" / str(PR) / "r1-ui"
        self.review_dir.mkdir(parents=True)
        verdict = self.review_dir / "ui-verdict.md"
        verdict.write_text(f"FAIL\nhead {HEAD}\nFindings:\n- P1 browser:0 - screenshot unavailable - retry\n", encoding="utf-8")
        self.pc.write_readonly_proof(self.review_dir, HEAD)

    def review_context(self, state=None):
        return types.SimpleNamespace(
            pc=self.pc,
            pr=PR,
            a=types.SimpleNamespace(ui_model="vision", fix_model="fix", no_post=True),
            counts=defaultdict(int, ui_fails=1),
            ui_tag=1,
            head=HEAD,
            uhead=HEAD,
            uvp=self.review_dir / "ui-verdict.md",
            st0=state or {},
            why="",
        )

    def test_unanswered_ui_fail_is_reused(self):
        ctx = self.review_context()

        self.assertEqual(chain_steps.agent_ui_review(ctx, {}), "fail")
        self.assertEqual(ctx.uv, "FAIL")
        self.assertEqual(self.agent_calls, [])

    def test_disputed_ui_fail_is_reviewed_again_with_fixer_evidence(self):
        first = self.review_context()
        self.assertEqual(chain_steps.agent_ui_review(first, {}), "fail")
        self.assertEqual(chain_steps.agent_ui_fix(first, {}), "disputed")

        state_path = self.pc.state_path(PR)
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        next_run = self.review_context(state)

        self.assertEqual(chain_steps.agent_ui_review(next_run, {}), "pass")
        self.assertEqual(len(self.agent_calls), 1)
        self.assertIn(DISPUTE_EVIDENCE, self.agent_calls[0])
        prompt = (ROOT / "chain/prompts/ui-review.md").read_text(encoding="utf-8")
        self.assertIn("{{FIXER_EVIDENCE}}", prompt)

    def test_unresolved_retry_keeps_dispute_evidence_for_next_review(self):
        dispute = {"head": HEAD, "evidence": DISPUTE_EVIDENCE}
        self.pc.set_state(PR, ui_dispute=dispute)
        review_evidence = []

        def rejected_review(_pr, _rnd, _head, _args, extra=None):
            review_evidence.append(extra)
            return None, self.review_dir / "ui-verdict.md", HEAD

        self.pc.ui_review = rejected_review
        first_state = json.loads(self.pc.state_path(PR).read_text(encoding="utf-8"))
        first = self.review_context(first_state)
        self.assertEqual(chain_steps.agent_ui_review(first, {}), "no_verdict")

        state = json.loads(self.pc.state_path(PR).read_text(encoding="utf-8"))
        self.assertEqual(state["ui_dispute"], dispute)

        def passing_review(_pr, _rnd, _head, _args, extra=None):
            review_evidence.append(extra)
            return "PASS", self.review_dir / "ui-verdict.md", HEAD

        self.pc.ui_review = passing_review
        next_run = self.review_context(state)
        self.assertEqual(chain_steps.agent_ui_review(next_run, {}), "pass")
        self.assertEqual(review_evidence, [DISPUTE_EVIDENCE, DISPUTE_EVIDENCE])

    def test_dispute_after_rest_still_gets_a_fresh_review(self):
        dispute = {"head": HEAD, "evidence": DISPUTE_EVIDENCE}
        self.pc.set_state(PR, ui_dispute=dispute, ui_dispute_retry_head=HEAD)
        review_evidence = []

        def passing_review(_pr, _rnd, _head, _args, extra=None):
            review_evidence.append(extra)
            return "PASS", self.review_dir / "ui-verdict.md", HEAD

        self.pc.ui_review = passing_review
        state = json.loads(self.pc.state_path(PR).read_text(encoding="utf-8"))
        next_run = self.review_context(state)

        self.assertEqual(chain_steps.agent_ui_review(next_run, {}), "pass")
        self.assertEqual(review_evidence, [DISPUTE_EVIDENCE])


if __name__ == "__main__":
    unittest.main()
