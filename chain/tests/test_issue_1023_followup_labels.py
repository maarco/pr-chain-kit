"""#1023: a small finding is filed also where the repository lacks its label, and it never stops the pull request."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("prchain_1023", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

import github  # noqa: E402
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority  # noqa: E402
from shared_publisher import Publisher  # noqa: E402

VERDICT = "PASS\nhead x\nFindings:\nnone\nFollow-up:\n- P3 a.py:3 - drops the row - an empty name - run a.py\nSummary: ok\n"


class FollowupLabels(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True)
        subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / "host")], check=True, capture_output=True)
        self.authority = SharedAuthority(GitPushRefStore(root / "host"), verify_delay_seconds=0)
        self.resource = ResourceIdentity(pc.CFG.slug, ResourceKind.PR, 7)
        claim = self.authority.acquire(self.resource, "machine-a", "run-a")
        owner = SimpleNamespace(
            kind="pr", number=7, resource=self.resource, generation=claim.record.generation, run_id="run-a",
            snapshot=claim, authority=self.authority, supervisor=None, publisher=Publisher(self.authority, claim))
        self.labels, self.issues, self.comments = {"bug": "d73a4a"}, [], []
        self.refuse_label = self.refuse_issue = self.lose_issue = self.gone_label = None
        self.logs, self.rows = [], []
        for target, name, value in (
            (pc, "WORK", root), (pc, "STOPFILE", root / "STOP"), (pc, "DRY", False), (pc, "SHARED_OWNER", owner),
            (pc, "SHARED_BATCH_PUBLISHER", None), (pc.config, "SHARED_CONFIG", {"github": {}}),
            (pc, "bug_template", lambda: ("", [])), (pc, "ledger", lambda **row: self.rows.append(row)),
            (pc, "log", self.logs.append), (github, "run", self.github)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.verdict = root / "verdict.md"
        self.verdict.write_text(VERDICT)

    def github(self, args, *, check=False, **_more):
        """GitHub and its command line program: one unknown label refuses the whole issue."""
        args = list(map(str, args))

        def answer(out="", code=0, err=""):
            if code and check:
                raise github.GitHubError(err)
            return SimpleNamespace(returncode=code, stdout=out if isinstance(out, str) else json.dumps(out), stderr=err)

        def flags(name):
            return [args[i + 1] for i, item in enumerate(args) if item == name]

        if args[:2] == ["label", "create"]:
            if self.refuse_label:
                return answer(code=1, err=self.refuse_label)
            if args[2] in self.labels and "--force" not in args:
                return answer(code=1, err=f'label with name "{args[2]}" already exists; use `--force` to update')
            self.labels[args[2]] = flags("--color")[0]
            return answer()
        if args[:2] == ["issue", "create"]:
            unknown = [name for name in flags("--label") if name not in self.labels]
            if unknown:
                return answer(code=1, err=f"could not add label: '{unknown[0]}' not found")
            if self.refuse_issue:
                return answer(code=1, err=self.refuse_issue)
            if self.lose_issue:
                return answer(code=1, err=self.lose_issue)
            self.issues.append({"labels": flags("--label"), "body": Path(flags("--body-file")[0]).read_text()})
            return answer(f"https://github.com/{pc.REPO}/issues/{50 + len(self.issues)}\n")
        if args[:2] == ["pr", "comment"]:
            self.comments.append(args)
            return answer(f"https://github.com/{pc.REPO}/pull/7#issuecomment-1\n")
        if args == ["api", "user"]:
            return answer({"login": "bot"})
        if args[0] == "api" and "/labels/" in args[1]:
            name = args[1].split("/labels/")[1].replace("%2F", "/")
            found = name in self.labels
            if name == self.gone_label:
                self.labels.pop(name, None)  # somebody deletes it right after this answer
            return answer({"name": name}) if found else answer(code=1, err="gh: Not Found (HTTP 404)")
        if args[0] == "api" and "/issues" in args[1]:
            return answer([[]])
        raise AssertionError(args)

    def attempt(self, step, *args):
        try:
            step(*args)
        except RuntimeError as exc:
            return f"stopped: {exc}"
        return "went on"

    def file(self):
        return self.attempt(pc.file_followups, 7, self.verdict)

    def pending(self):
        return self.authority.read(self.resource).record.pending_effect

    def test_a_missing_label_is_made_and_the_issue_is_filed(self):
        self.assertEqual(self.file(), "went on")
        self.assertEqual([issue["labels"] for issue in self.issues], [["bug", "priority/p3"]])
        self.assertIn("priority/p3", self.labels)
        self.assertEqual(self.labels["bug"], "d73a4a", "a label that exists keeps its color")
        self.assertIsNone(self.pending())

    def test_a_label_github_refuses_is_left_out(self):
        self.refuse_label = "HTTP 403: Resource not accessible by integration"
        self.assertEqual(self.file(), "went on")
        self.assertEqual([issue["labels"] for issue in self.issues], [["bug"]])
        self.assertTrue([line for line in self.logs if "priority/p3" in line])
        self.assertIsNone(self.pending())

    def test_a_label_deleted_after_the_look_does_not_lose_the_issue(self):
        self.labels["priority/p3"] = "ededed"
        self.gone_label = "priority/p3"
        self.assertEqual(self.file(), "went on")
        self.assertEqual([issue["labels"] for issue in self.issues], [[]])
        self.assertTrue(self.rows[-1]["ok"])
        self.assertIsNone(self.pending())

    def test_a_refused_issue_lets_the_review_go_on(self):
        self.labels["priority/p3"] = "ededed"
        for refusal in ("the 'example/project' repository has disabled issues",
                        "HTTP 403: Resource not accessible by integration (https://api.github.com/graphql)"):
            with self.subTest(refusal):
                self.refuse_issue = refusal
                self.verdict.write_text(VERDICT.replace("the row", refusal[:12]))  # a new request each time, not a stored answer
                self.assertEqual(self.file(), "went on")
                self.assertIsNone(self.pending())
                self.assertEqual((self.rows[-1]["stage"], self.rows[-1]["ok"]), ("followup-issue", False))
                self.assertTrue([line for line in self.logs if "could not be filed" in line])
        note = ("gh", "pr", "comment", "7", "-R", pc.REPO, "--body", "the next note of the review")
        self.assertEqual(self.attempt(pc.sh, *note), "went on")
        self.assertEqual(len(self.comments), 1)

    def test_a_temporary_label_lookup_timeout_does_not_stop_filing(self):
        self.labels["priority/p3"] = "ededed"
        fake = self.github

        def timeout(args, **kwargs):
            args = list(map(str, args))
            if args[:1] == ["api"] and "/labels/" in args[1]:
                raise RuntimeError("gh api labels request timed out")
            return fake(args, **kwargs)

        with patch.object(github, "run", timeout):
            self.assertEqual(self.file(), "went on")
        self.assertEqual(len(self.issues), 1)
        self.assertIsNone(self.pending())

    def test_a_rate_limited_issue_refusal_settles_the_shared_effect(self):
        self.labels["priority/p3"] = "ededed"
        fake = self.github

        def limited(args, **kwargs):
            if list(map(str, args))[:2] == ["issue", "create"]:
                return SimpleNamespace(returncode=75, stdout="", stderr="GitHub rate limit active")
            return fake(args, **kwargs)

        with patch.object(github, "run", limited):
            self.assertEqual(self.file(), "went on")
        self.assertIsNone(self.pending())
        self.assertEqual((self.rows[-1]["stage"], self.rows[-1]["ok"]), ("followup-issue", False))
        self.assertTrue([line for line in self.logs if "could not be filed" in line])

    def test_a_blocked_shared_rate_gate_does_not_stop_the_followup(self):
        self.labels["priority/p3"] = "ededed"

        def blocked(_resource):
            raise github.Limited("core", 9999999999)

        with patch.object(github, "guard_for", return_value=SimpleNamespace(check=blocked)):
            self.assertEqual(self.file(), "went on")
        self.assertIsNone(self.pending())
        self.assertEqual((self.rows[-1]["stage"], self.rows[-1]["ok"]), ("followup-issue", False))
        self.assertTrue([line for line in self.logs if "could not be filed" in line])

    def test_an_issue_whose_answer_got_lost_stays_open_in_the_claim(self):
        self.labels["priority/p3"] = "ededed"
        for lost in ("HTTP 502: Bad Gateway", "HTTP 408: Request Timeout", "error connecting to api.github.com"):
            with self.subTest(lost):
                self.lose_issue = lost
                self.verdict.write_text(VERDICT.replace("the row", lost[:12]))
                self.file()
                left = self.pending() or {}
                self.assertEqual(left.get("kind"), "github-timeline")
                self.authority.drop_effect(pc.SHARED_OWNER.snapshot, left["operation_id"])

    def test_scout_files_issue_when_label_lookup_times_out(self):
        root = Path(pc.WORK)

        def sh(*args, **_kwargs):
            if args[:2] == ("gh", "api") and "/labels/" in args[2]:
                raise RuntimeError("label lookup timed out")
            if args[:3] == ("gh", "issue", "create"):
                return SimpleNamespace(returncode=0, stdout=f"https://github.com/{pc.REPO}/issues/51\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="0" * 40 + "\n", stderr="")

        def agent(_role, _model, _brief, _wt, outdir, _pr):
            (outdir / "issues.json").write_text('[{"title":"new finding","body":"details"}]')

        with (patch.object(pc, "NO_BUILD", root / "NO_BUILD"), patch.object(pc, "WT_ROOT", root / "worktrees"),
              patch.object(pc, "sh", sh), patch.object(pc, "make_wt", lambda *_a, **_k: None),
              patch.object(pc, "drop_wt", lambda *_a, **_k: None), patch.object(pc, "run_agent", agent),
              patch.object(pc, "render", lambda *_a, **_k: "scout brief"),
              patch.object(pc, "src_path", lambda *_a, **_k: root),
              patch.object(pc, "gh_client", lambda: SimpleNamespace(issues=lambda **_k: []))):
            result = pc.scout(SimpleNamespace(scout_model="local-test", scout_max=1))
        self.assertEqual(result, "ISSUES-CREATED [51]")


if __name__ == "__main__":
    unittest.main()
