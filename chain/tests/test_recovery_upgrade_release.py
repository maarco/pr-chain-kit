"""Work saved by the last release resumes on this code, with the config files that release wrote.

The release's code comes from its git tag (git archive into a scratch folder). A child process with that tree on its
path saves a checkpoint through the real authority on a local git remote, in a throwaway HOME. This code then loads the
release's config files and resumes that checkpoint. No copy of the new code does the saving.
"""
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import shared_checkpoint  # noqa: E402, RUF100
import shared_config  # noqa: E402, RUF100
import shared_steps  # noqa: E402, RUF100
from shared_authority import (  # noqa: E402, RUF100
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)

RESOURCE = ResourceIdentity("example/project", ResourceKind.PR, 7)

# Runs under the release's own tree (its chain/ on sys.path). Prints one JSON line last.
SAVE_WITH_RELEASE = r"""
import json, subprocess, sys
from pathlib import Path
release, work = Path(sys.argv[1]), Path(sys.argv[2])
sys.path[:0] = [str(release / "chain"), str(release / "chain" / "tests")]
import shared_checkpoint, shared_config
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority
from test_shared_checkpoint import git, make_remote_repo
settings = json.loads((release / "chain" / "tests" / "test-settings.json").read_text(encoding="utf-8"))
config_json = shared_config.create_manifest(work / "config", release, settings)
remote, repo = make_remote_repo(work / "remote-case")
resource = ResourceIdentity("example/project", ResourceKind.PR, 7)
authority = SharedAuthority(GitPushRefStore(repo), verify_delay_seconds=0, heartbeat_interval_seconds=10,
                            missed_heartbeat_count=3, monotonic=lambda: 0.0, utc_ms_clock=lambda: 123456)
owner = authority.acquire(resource, "env-release", "run-release")
worker = work / "worker"
subprocess.run(["git", "clone", "--quiet", "--no-local", str(repo), str(worker)], check=True)
(worker / "file.txt").write_text("staged change\n", encoding="utf-8")
git(worker, "add", "file.txt")
(worker / "file.txt").write_text("working change\n", encoding="utf-8")
saved = shared_checkpoint.capture_checkpoint(worker, repository=resource.repository, resource=resource,
                                             generation=owner.record.generation, run_id=owner.record.run_id,
                                             stage="BUILD", config_version="release-saved")
published = shared_checkpoint.publish_checkpoint(
    authority, resource, saved,
    checkpoint_ref=shared_checkpoint.checkpoint_ref_for(resource, owner.record.generation, owner.record.run_id),
    expected_checkpoint_oid=None)
assert published.status == "confirmed", published.detail
print(json.dumps({"run_id": owner.record.run_id, "repo": str(repo), "config": str(config_json)}))
"""


class UpgradeFromLastRelease(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def test_work_saved_by_the_last_release_resumes_on_this_code(self):
        # The last release is the highest version tag. Tags are fetched by CI's fetch-depth 0 checkout.
        listed = subprocess.run(
            ["git", "-C", str(ROOT), "tag", "--list", "v[0-9]*", "--sort=-v:refname"],
            capture_output=True, text=True, check=True,
        )
        tag = listed.stdout.split()[0] if listed.stdout.split() else ""
        self.assertTrue(tag, "no release tag in this checkout")

        release = self.tmp / "release"
        archive = subprocess.run(["git", "-C", str(ROOT), "archive", tag], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(release, filter="data")

        home = self.tmp / "home"
        home.mkdir()
        child = subprocess.run(
            [sys.executable, "-B", "-c", SAVE_WITH_RELEASE, str(release), str(self.tmp / "release-work")],
            check=False, env={**os.environ, "HOME": str(home)}, capture_output=True, text=True, timeout=300,
        )
        self.assertEqual(child.returncode, 0, f"{tag} could not save work:\n{child.stderr[-1500:]}")
        saved = json.loads(child.stdout.strip().splitlines()[-1])

        # The release's config files, read by this code.
        manifest, *_ = shared_config.load_manifest(saved["config"])
        repo = Path(saved["repo"])
        authority = SharedAuthority(GitPushRefStore(repo), verify_delay_seconds=0, heartbeat_interval_seconds=10,
                                    missed_heartbeat_count=3, monotonic=lambda: 0.0, utc_ms_clock=lambda: 123456)
        ctx = types.SimpleNamespace(
            pc=types.SimpleNamespace(log=lambda *_a, **_k: None),
            shared=types.SimpleNamespace(config=manifest, workflow=manifest.get("workflow") or {},
                                         authority=authority, restored_state={}),
            why="",
        )
        remote_state = shared_steps._read_remote_checkpoint(ctx, RESOURCE)
        self.assertEqual(remote_state.manifest["run_id"], saved["run_id"], f"{tag} checkpoint resumed as another run")

        restored = shared_checkpoint.restore_for_resource(
            authority, authority.read(RESOURCE), RESOURCE, self.tmp, worktree_root=self.tmp / "worktree",
        )
        self.assertIsNotNone(restored, f"{tag} checkpoint restored nothing")
        self.assertEqual((restored.worktree / "file.txt").read_text(encoding="utf-8"), "working change\n")


if __name__ == "__main__":
    unittest.main()
