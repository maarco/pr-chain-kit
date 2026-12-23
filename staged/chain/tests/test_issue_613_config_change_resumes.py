"""#613: a model or settings change must never strand work that was saved before it."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import shared_checkpoint
import shared_steps
from shared_authority import ResourceIdentity, ResourceKind
from shared_checkpoint import (
    CheckpointIntegrityError,
    capture_checkpoint,
    validate_checkpoint,
)
from test_shared_checkpoint import make_repo

RESOURCE = ResourceIdentity("example/project", ResourceKind.PR, 7)
SAVED = {"models": {"role_models": {"escalate": "cmd:model-a"}}, "settings": {"limits": {"rounds": 4}}}


class ConfigChangeResumes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def resume(self, config, run_id="run-1"):
        repo = make_repo(self.tmp / "repo")
        saved = capture_checkpoint(
            repo, repository=RESOURCE.repository, resource=RESOURCE, generation="generation-1", run_id="run-1",
            stage="BUILD", config_version=shared_steps.checkpoint_config_version(SAVED),
        )

        def read(_authority, resource, *, config_version=None, **_limits):
            return validate_checkpoint(
                repo, saved.commit_oid, repository=resource.repository, resource=resource,
                generation="generation-1", run_id=run_id, config_version=config_version,
            )

        ctx = SimpleNamespace(pc=SimpleNamespace(WORK=self.tmp), shared=SimpleNamespace(config=config, workflow={}))
        with patch.object(shared_steps, "_authority", return_value=object()), patch.object(
            shared_checkpoint, "read_checkpoint_manifest_for_resource", side_effect=read
        ):
            return shared_steps._read_remote_checkpoint(ctx, RESOURCE)

    def test_model_change_resumes(self):
        changed = {**SAVED, "models": {"role_models": {"escalate": "cmd:model-b"}, "profiles": {"Custom": {}}}}
        self.assertEqual(self.resume(changed).manifest["stage"], "BUILD")

    def test_settings_change_resumes(self):
        self.assertEqual(self.resume({**SAVED, "settings": {"limits": {"rounds": 9}}}).manifest["stage"], "BUILD")

    def test_checkpoint_from_another_run_is_still_refused(self):
        with self.assertRaises(CheckpointIntegrityError):
            self.resume(SAVED, run_id="run-2")


if __name__ == "__main__":
    unittest.main()
