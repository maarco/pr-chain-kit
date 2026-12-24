"""A divergent fixer checkpoint must not strand an approved PR."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
import shared_steps
from test_shared_checkpoint import git, make_finish_context, make_pr_claim_fixture
from shared_authority import GitPushRefStore, SharedAuthority


class DivergedCheckpointTest(unittest.TestCase):
    def test_final_save_replaces_diverged_checkpoint_and_releases_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote, repo, resource, original, _, policy, version, authority, info = make_pr_claim_fixture(root / "remote", 662)
            ctx, _ = make_finish_context(root / "host", repo, authority, resource, policy, info, original, "run-a", {"head": original})
            logs = []
            ctx.pc.log = logs.append
            for index in range(6):
                git(repo, "commit", "--allow-empty", "-m", f"fixer orphan work {index}")
            fixer = git(repo, "rev-parse", "HEAD")
            with patch.object(shared_steps, "_visibility", lambda *_args, **_kwargs: None):
                old = shared_steps._publish_checkpoint_from_worktree(ctx, ctx.shared.owner, repo)
                self.assertEqual(old.status, "confirmed")
                git(repo, "reset", "--hard", original)
                git(repo, "commit", "--allow-empty", "-m", "other branch update")
                git(repo, "push", "origin", info["headRefName"])
                head = git(repo, "rev-parse", "HEAD")
                info["headRefOid"] = head
                refused = shared_steps._final_parked_checkpoint(ctx, ctx.shared.owner)
                self.assertEqual(refused.status, "rejected")
                self.assertIn("not pinned", refused.detail)
                self.assertEqual(authority.read(resource).record.checkpoint_oid, old.checkpoint_oid)
                ctx.head = head
                run = subprocess.run

                def fail_ancestor(args, **kwargs):
                    if "--is-ancestor" in args:
                        return subprocess.CompletedProcess(args, 128, stdout=b"", stderr=b"error")
                    return run(args, **kwargs)

                with patch.object(shared_steps.subprocess, "run", side_effect=fail_ancestor):
                    refused = shared_steps._final_parked_checkpoint(ctx, ctx.shared.owner)
                self.assertEqual(refused.status, "rejected")
                self.assertIn("cannot be advanced", refused.detail)
                self.assertEqual(authority.read(resource).record.checkpoint_oid, old.checkpoint_oid)
                self.assertEqual(shared_steps.finish(ctx, "READY", {"group": "waiting", "means": "ready"}), "READY")

            self.assertTrue(any(fixer[:7] in line and "fixer orphan work" in line for line in logs), logs)
            self.assertFalse(any("fixer orphan work 0" in line for line in logs), logs)
            self.assertEqual(sum("fixer orphan work" in line for line in "\n".join(logs).splitlines()), 5)
            parked = authority.read(resource)
            self.assertEqual(parked.record.lifecycle.value, "waiting")
            self.assertNotEqual(parked.record.checkpoint_oid, old.checkpoint_oid)
            final = shared_checkpoint.read_checkpoint_manifest_for_resource(authority, resource, config_version=version)
            self.assertEqual(final.manifest["base_oid"], head)
            tree = git(repo, "rev-parse", f"{head}^{{tree}}")
            self.assertEqual(final.manifest["staged_tree_oid"], tree)
            self.assertEqual(final.manifest["working_tree_oid"], tree)
            clone = root / "other"
            subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True, capture_output=True)
            other = SharedAuthority(GitPushRefStore(clone), verify_delay_seconds=0)
            resumed = other.acquire(resource, "host-b", "run-b", expected_oid=parked.oid,
                                    wake_condition_satisfied=True, owned_branch_ref=f"refs/heads/{info['headRefName']}")
            self.assertEqual(resumed.record.lifecycle.value, "claimed")


if __name__ == "__main__":
    unittest.main()
