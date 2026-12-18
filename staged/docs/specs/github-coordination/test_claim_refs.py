"""Exercise the proposed conditional ref writes against a temporary local Git repo."""

import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier


class ClaimRefsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "claims.git"
        # Keep host Git configuration, refs, and object storage out of the probe.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(
            ["git", "init", "--bare", "--quiet", "--object-format=sha1", str(self.repo)],
            env=self.env, check=True,
        )
        self.tree = self.git("mktree", stdin="").stdout.strip()
        self.issue = "refs/heads/pr-chain-state/issue-34"
        self.pr = "refs/heads/pr-chain-state/pr-1"
        self.checkpoint = "refs/heads/pr-chain-state/checkpoint-34"
        self.absent = "0" * 40

    def git(self, *args, stdin=None, check=True):
        return subprocess.run(
            ["git", "--git-dir", str(self.repo), "-c", "user.name=probe",
             "-c", "user.email=probe@example.invalid", *args],
            input=stdin, text=True, capture_output=True, env=self.env, check=check,
        )

    def commit(self, record):
        return self.git("commit-tree", self.tree, stdin=record).stdout.strip()

    def revision(self, ref):
        return self.git("rev-parse", "--verify", ref).stdout.strip()

    def transact(self, *updates):
        commands = ["start"]
        for ref, expected, new in updates:
            commands.append(f"update {ref} {new} {expected}")
        commands.extend(["prepare", "commit"])
        return self.git("update-ref", "--stdin", stdin="\n".join(commands) + "\n", check=False)

    def test_first_claim_with_same_visible_timestamp(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for i in range(50):
                ref = f"refs/heads/pr-chain-state/issue-{i}"
                candidates = [self.commit(f"utc_ms=1000 run={i}-{host}") for host in ("a", "b")]
                ready = Barrier(2)

                def compete(candidate, ready=ready, ref=ref):
                    ready.wait(timeout=10)
                    return self.transact((ref, self.absent, candidate)).returncode == 0

                won = list(pool.map(compete, candidates))
                self.assertEqual(sum(won), 1, f"race {i}")
                self.assertEqual(self.revision(ref), candidates[won.index(True)])

    def test_handoff_keeps_issue_until_verified_pr_can_advance(self):
        issue_owner = self.commit("issue owned")
        pr_owner = self.commit("PR owned and linked, awaiting verification")
        pending = self.commit("issue owned, handoff pending")
        self.git("update-ref", self.issue, issue_owner)
        tx = self.transact((self.issue, issue_owner, pending), (self.pr, self.absent, pr_owner))
        self.assertEqual(tx.returncode, 0, tx.stderr)
        self.assertEqual(self.revision(self.issue), pending)
        self.assertEqual(self.revision(self.pr), pr_owner)

        # The workflow performs the time delay and uncached verification.
        # Model the ref transaction submitted after that verification.
        linked = self.commit("issue released, PR association retained")
        verified = self.commit("verified PR generation can start")
        observed = self.revision(self.pr)
        self.assertEqual(observed, pr_owner)
        tx = self.transact((self.issue, pending, linked), (self.pr, observed, verified))
        self.assertEqual(tx.returncode, 0, tx.stderr)
        self.assertEqual(self.revision(self.issue), linked)
        self.assertEqual(self.revision(self.pr), verified)

    def test_pr_owner_changes_between_verification_and_issue_release(self):
        pending = self.commit("issue owned, handoff pending")
        observed = self.commit("PR generation before verification")
        replacement = self.commit("new PR generation")
        self.git("update-ref", self.issue, pending)
        self.git("update-ref", self.pr, observed)
        self.git("update-ref", self.pr, replacement, observed)
        tx = self.transact((self.issue, pending, self.commit("release")),
                           (self.pr, observed, self.commit("stale confirmation")))
        self.assertNotEqual(tx.returncode, 0)
        self.assertEqual(self.revision(self.issue), pending)
        self.assertEqual(self.revision(self.pr), replacement)

    def test_pr_already_owned_retains_issue_claim(self):
        issue_owner = self.commit("issue owner")
        pr_owner = self.commit("existing PR owner")
        self.git("update-ref", self.issue, issue_owner)
        self.git("update-ref", self.pr, pr_owner)
        tx = self.transact((self.issue, issue_owner, self.commit("issue linked")),
                           (self.pr, self.absent, self.commit("new PR owner")))
        self.assertNotEqual(tx.returncode, 0)
        self.assertEqual(self.revision(self.issue), issue_owner)
        self.assertEqual(self.revision(self.pr), pr_owner)

    def test_late_checkpoint_and_reacquisition(self):
        old = self.commit("original generation")
        replacement = self.commit("replacement generation")
        self.git("update-ref", self.issue, old)
        self.git("update-ref", self.issue, replacement, old)
        tx = self.transact((self.issue, old, self.commit("late heartbeat")),
                           (self.checkpoint, self.absent, self.commit("late checkpoint")))
        self.assertNotEqual(tx.returncode, 0)
        self.assertEqual(self.revision(self.issue), replacement)
        self.assertEqual(self.git("show-ref", "--verify", "--quiet", self.checkpoint, check=False).returncode, 1)

        released = self.commit("eligible for a future run")
        next_owner = self.commit("fresh generation")
        self.git("update-ref", self.issue, released, replacement)
        tx = self.transact((self.issue, released, next_owner))
        self.assertEqual(tx.returncode, 0, tx.stderr)
        self.assertNotEqual(self.transact((self.issue, released, self.commit("delayed claim"))).returncode, 0)
        self.assertEqual(self.revision(self.issue), next_owner)


if __name__ == "__main__":
    unittest.main()
