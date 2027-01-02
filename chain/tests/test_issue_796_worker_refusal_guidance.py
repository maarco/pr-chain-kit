"""Issue 796: committer briefs explain secret-like fixtures and preserve refusal details."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("pc796", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
sys.modules[loader.name] = pc
loader.exec_module(pc)
sys.path.insert(0, str(ROOT / "chain"))
worker_loader = importlib.machinery.SourceFileLoader(
    "shared_worker_796", str(ROOT / "chain/shared_worker.py")
)
shared_worker = importlib.util.module_from_spec(
    importlib.util.spec_from_loader(worker_loader.name, worker_loader)
)
sys.modules[worker_loader.name] = shared_worker
worker_loader.exec_module(shared_worker)

checkpoint_loader = importlib.machinery.SourceFileLoader(
    "shared_checkpoint_796", str(ROOT / "chain/shared_checkpoint.py")
)
shared_checkpoint = importlib.util.module_from_spec(
    importlib.util.spec_from_loader(checkpoint_loader.name, checkpoint_loader)
)
sys.modules[checkpoint_loader.name] = shared_checkpoint
checkpoint_loader.exec_module(shared_checkpoint)


class WorkerRefusalGuidanceTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="issue-796-")
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name) / "work"
        self.work.mkdir()
        pc.WORK = self.work

    def render_saved_prompt(self, name, **values):
        prompt = Path(self.temporary.name) / "saved-prompt.md"
        prompt.write_text("Saved prompt from an older release.\n", encoding="utf-8")
        with patch.object(pc.config, "prompt_file", return_value=prompt):
            return pc.render(name, **values)

    def test_every_committer_brief_adds_the_rule_to_saved_prompt_text(self):
        for name in ("build.md", "fix.md", "review-fix.md", "redesign.md"):
            with self.subTest(prompt=name):
                brief = self.render_saved_prompt(name, ISSUE=796, PR=797)
                self.assertIn("complete secret-like value as a literal", brief)
                self.assertIn("at runtime from separate string parts", brief)

    def test_refusal_details_are_saved_for_issue_and_pr_and_added_to_next_brief(self):
        path = "chain/tests/test_issue_796_fixture.py"
        message = "isolated worker result was not accepted: worker committed secret-like content at " + path
        cases = (("build", "i796", "build.md", {"ISSUE": 796}, "issues", "796"),
                 ("fix", 797, "fix.md", {"PR": 797}, "prs", "797"))
        fixture_value = "ghp_" + "aB3" * 12

        with patch.object(pc, "provider_for_model", return_value=("fixture", {})), patch.object(pc, "ledger"):
            for role, resource, template, values, folder, number in cases:
                with self.subTest(resource=folder):
                    outdir = self.work / folder / number / "attempt"
                    pc._shared_agent_failure(role, "fixture", resource, outdir, None, message)
                    state_path = self.work / folder / number / "STATE.json"
                    self.assertTrue(state_path.is_file(), "secret-like refusal was not persisted")
                    saved = json.loads(state_path.read_text(encoding="utf-8"))
                    self.assertEqual(saved["worker_refusal"], {
                        "reason": "secret-like content",
                        "path": path,
                    })
                    brief = self.render_saved_prompt(template, **values)
                    self.assertIn("Previous worker refusal", brief)
                    self.assertIn(path, brief)
                    self.assertNotIn(fixture_value, brief)
                    self.assertNotIn(fixture_value, state_path.read_text(encoding="utf-8"))

    def test_other_unsafe_worker_results_are_not_mislabeled_as_secret_refusals(self):
        message = "isolated worker result was not accepted: worker committed unsafe content at unsafe-link"
        outdir = self.work / "prs" / "798" / "attempt"
        with patch.object(pc, "provider_for_model", return_value=("fixture", {})), patch.object(pc, "ledger"):
            pc._shared_agent_failure("fix", "fixture", 798, outdir, None, message)
        self.assertFalse((self.work / "prs" / "798" / "STATE.json").exists())

    def test_secret_like_refusal_path_is_redacted_from_handoff(self):
        secret_like_name = "ghp_" + "aB3" * 12
        message = "isolated worker result was not accepted: worker committed secret-like content at " + secret_like_name
        outdir = self.work / "prs" / "798" / "attempt"
        with patch.object(pc, "provider_for_model", return_value=("fixture", {})), patch.object(pc, "ledger"):
            pc._shared_agent_failure("fix", "fixture", 798, outdir, None, message)
        state_path = self.work / "prs" / "798" / "STATE.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        brief = self.render_saved_prompt("fix.md", PR=798)
        handoff = pc.scrub(pc.worker_refusal_summary(saved["worker_refusal"]))
        for text in (state_path.read_text(encoding="utf-8"), (outdir / "err.txt").read_text(encoding="utf-8"), brief, handoff):
            self.assertNotIn(secret_like_name, text)
        self.assertIn("[redacted]", handoff)

    def test_newline_in_refusal_path_is_saved_and_escaped_in_next_brief(self):
        path = "chain/tests/test_issue_796_\nfixture.py"
        message = "isolated worker result was not accepted: worker committed secret-like content at " + path
        outdir = self.work / "issues" / "799" / "attempt"
        with patch.object(pc, "provider_for_model", return_value=("fixture", {})), patch.object(pc, "ledger"):
            pc._shared_agent_failure("build", "fixture", "i799", outdir, None, message)
        state_path = self.work / "issues" / "799" / "STATE.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["worker_refusal"]["path"], path)
        brief = self.render_saved_prompt("build.md", ISSUE=799)
        self.assertIn(r"test_issue_796_\nfixture.py", brief)

    def test_refusal_path_escape_does_not_collide_with_literal_backslash(self):
        newline_path = "src/a\nb.py"
        literal_path = r"src/a\nb.py"

        newline_code = pc.worker_refusal_path_code(newline_path)
        literal_code = pc.worker_refusal_path_code(literal_path)

        self.assertNotEqual(newline_code, literal_code)
        self.assertEqual(newline_code, "`src/a\\nb.py`")
        self.assertEqual(literal_code, "`src/a\\\\nb.py`")

    def test_long_and_backtick_refusal_paths_remain_exact(self):
        paths = (
            "nested/" * 35 + "unique-secret-refused-fixture.py",
            "chain/tests/refused`fixture.py",
        )
        for path in paths:
            with self.subTest(path=path):
                refusal = {"reason": "secret-like content", "path": path}
                pc.remember_worker_refusal(800, refusal)
                brief = self.render_saved_prompt("fix.md", PR=800)
                self.assertIn(path, brief)
                self.assertIn(path, pc.worker_refusal_summary(refusal))

    def test_actual_worker_checkpoint_refusal_is_persisted_with_reason_and_path(self):
        repository = self.work / "worker-repository"
        repository.mkdir()

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(repository), *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "-q")
        git("config", "user.email", "worker-test@example.invalid")
        git("config", "user.name", "Worker test")
        (repository / "README.md").write_text("base\n", encoding="utf-8")
        git("add", "README.md")
        git("commit", "-q", "-m", "base")
        base = git("rev-parse", "HEAD")
        fixture_value = "ghp_" + "aB3" * 12
        (repository / "fixture.py").write_text(
            f"key = {fixture_value!r}\n", encoding="utf-8"
        )
        git("add", "fixture.py")
        git("commit", "-q", "-m", "worker fixture")
        head = git("rev-parse", "HEAD")

        with self.assertRaisesRegex(
            shared_worker.WorkerIsolationError, "secret-like content at fixture.py"
        ) as raised:
            shared_worker._validate_worker_commit_history(
                repository, base, head, (), max_file_bytes=1024
            )

        message = f"isolated worker result was not accepted: {raised.exception}"
        outdir = self.work / "prs" / "801" / "attempt"
        with patch.object(pc, "provider_for_model", return_value=("fixture", {})), patch.object(
            pc, "ledger"
        ):
            pc._shared_agent_failure("fix", "fixture", 801, outdir, None, message)
        state_path = self.work / "prs" / "801" / "STATE.json"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(
            saved["worker_refusal"],
            {"reason": "secret-like content", "path": "fixture.py"},
        )

    def test_runtime_assembled_fixture_is_allowed_but_complete_literal_is_refused(self):
        assembled_source = 'key = "ghp_" + "aB3" * 12\n'
        shared_checkpoint._check_content("fixture.py", "100644", assembled_source.encode(), 1024)

        literal_value = "ghp_" + "aB3" * 12
        literal_source = f"key = {literal_value!r}\n"
        with self.assertRaisesRegex(shared_checkpoint.CheckpointPolicyError, "secret-like"):
            shared_checkpoint._check_content("fixture.py", "100644", literal_source.encode(), 1024)

    def test_staged_secret_refusal_is_persisted_for_the_next_brief(self):
        repository = self.work / "staged-worker-repository"
        repository.mkdir()

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(repository), *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "-q")
        git("config", "user.email", "worker-test@example.invalid")
        git("config", "user.name", "Worker test")
        (repository / "README.md").write_text("base\n", encoding="utf-8")
        git("add", "README.md")
        git("commit", "-q", "-m", "base")
        fixture_value = "ghp_" + "aB3" * 12
        sandbox = shared_worker.IsolatedCommand(
            ["true"], repository, backend="host", workspace_writable=True
        )
        try:
            worker_root = sandbox.workspace_git_root
            self.assertIsNotNone(worker_root)
            (worker_root / "fixture.py").write_text(
                f"key = {fixture_value!r}\n", encoding="utf-8"
            )
            subprocess.run(
                ["git", "-C", str(worker_root), "add", "fixture.py"],
                check=True,
                capture_output=True,
                text=True,
            )
            with self.assertRaisesRegex(
                shared_worker.WorkerIsolationError,
                "worker workspace failed checkpoint policy: secret-like content blocks checkpoint capture: fixture.py",
            ) as raised:
                sandbox.sync_git_workspace()
            message = f"isolated worker result was not accepted: {raised.exception}"
            outdir = self.work / "prs" / "802" / "attempt"
            with patch.object(pc, "provider_for_model", return_value=("fixture", {})), patch.object(
                pc, "ledger"
            ):
                pc._shared_agent_failure("fix", "fixture", 802, outdir, None, message)
            state_path = self.work / "prs" / "802" / "STATE.json"
            self.assertTrue(state_path.is_file(), "secret-like staged refusal was not persisted")
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(
                saved.get("worker_refusal"),
                {"reason": "secret-like content", "path": "fixture.py"},
            )
            brief = self.render_saved_prompt("fix.md", PR=802)
            self.assertIn("Previous worker refusal", brief)
            self.assertIn("fixture.py", brief)
            self.assertNotIn(fixture_value, state_path.read_text(encoding="utf-8"))
            self.assertNotIn(fixture_value, brief)
        finally:
            sandbox.close()


if __name__ == "__main__":
    unittest.main()
