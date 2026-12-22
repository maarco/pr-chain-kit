"""Every leaf of the shared manifest can change without stopping a resume.

The work is saved once through the real SharedAuthority on a local git remote. Then every leaf of the loaded shared
manifest is changed by itself, one at a time, and the saved work is read through the resume read path
(shared_steps._read_remote_checkpoint). That read depends on the checkpoint settings only (exclusions and size limits),
so restore runs once per distinct set of those settings, and the restored file must match the saved work. No stub
stands in for the reader or the authority. A leaf that legitimately stops a resume goes in EXPECTED_BLOCKS with the
reason. The test fails when a new leaf is blocked, and when a listed leaf is no longer blocked. Leaves come from the
loaded manifest, so a new setting is swept without editing this file.
"""
import copy
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import fixture_config
import shared_checkpoint
import shared_config
import shared_steps
from shared_authority import (
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from test_shared_checkpoint import git, make_remote_repo

RESOURCE = ResourceIdentity("example/project", ResourceKind.PR, 7)
# "section.path": reason. A leaf whose change legitimately stops a resume is named here. Empty: none does.
EXPECTED_BLOCKS: dict[str, str] = {}
# Proof runs only (a mutation check that must go red on a few leaves). CI never sets SWEEP_LIMIT.
LIMIT = int(__import__("os").environ.get("SWEEP_LIMIT", "0") or 0)


def leaves(value, path=()):
    if isinstance(value, dict) and value:
        for key in sorted(value):
            yield from leaves(value[key], path + (key,))
    else:
        yield path, value


def changed(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, float):
        return value + 1.0
    if isinstance(value, str):
        return value + "-changed"
    if isinstance(value, list):
        return value + ["changed"]
    if isinstance(value, dict):
        return {**value, "changed": True}
    return "changed"  # None


def ctx_for(config, authority):
    return types.SimpleNamespace(
        pc=types.SimpleNamespace(log=lambda *_a, **_k: None),
        shared=types.SimpleNamespace(
            config=config, workflow=config.get("workflow") or {}, authority=authority, restored_state={}
        ),
        why="",
    )


class SettingsSweep(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def test_every_shared_leaf_changes_without_stopping_a_resume(self):
        manifest, _paths, _prompts, _guide = shared_config.load_manifest(fixture_config.make())
        sections = sorted(shared_config.SECTIONS)
        self.assertTrue(set(sections) <= set(manifest), "the loaded manifest lacks a shared section")
        all_leaves = [(sec, path, value) for sec in sections for path, value in leaves(manifest[sec])]
        self.assertGreater(len(all_leaves), 50, "the sweep must cover the real manifest, not a stub")
        sweep = all_leaves[:LIMIT] if LIMIT else all_leaves

        _remote, repo = make_remote_repo(self.tmp / "remote-case")
        authority = SharedAuthority(
            GitPushRefStore(repo),
            verify_delay_seconds=0,
            heartbeat_interval_seconds=10,
            missed_heartbeat_count=3,
            monotonic=lambda: 0.0,
            utc_ms_clock=lambda: 123456,
        )
        owner = authority.acquire(RESOURCE, "env-one", "run-remote")
        worker = self.tmp / "worker"
        subprocess.run(["git", "clone", "--quiet", "--no-local", str(repo), str(worker)], check=True)
        (worker / "file.txt").write_text("staged change\n", encoding="utf-8")
        git(worker, "add", "file.txt")
        (worker / "file.txt").write_text("working change\n", encoding="utf-8")
        saved = shared_checkpoint.capture_checkpoint(
            worker,
            repository=RESOURCE.repository,
            resource=RESOURCE,
            generation=owner.record.generation,
            run_id=owner.record.run_id,
            stage="BUILD",
            config_version="sweep-saved",  # the resume read does not gate on this value (#613)
        )
        published = shared_checkpoint.publish_checkpoint(
            authority,
            RESOURCE,
            saved,
            checkpoint_ref=shared_checkpoint.checkpoint_ref_for(RESOURCE, owner.record.generation, owner.record.run_id),
            expected_checkpoint_oid=None,
        )
        self.assertEqual(published.status, "confirmed", published.detail)

        restored_for = {}
        failures = {}
        for index, (sec, path, value) in enumerate(sweep):
            label = ".".join((sec,) + path)
            if index % 200 == 0:
                print(f"sweep {index}/{len(sweep)}", file=sys.stderr, flush=True)
            mutated = copy.deepcopy(manifest)
            node = mutated[sec]
            for key in path[:-1]:
                node = node[key]
            if path:
                node[path[-1]] = changed(value)
            else:
                mutated[sec] = changed(value)
            try:
                remote_state = shared_steps._read_remote_checkpoint(ctx_for(mutated, authority), RESOURCE)
                self.assertEqual(remote_state.manifest["run_id"], owner.record.run_id, "resumed another run")
                settings = ((mutated.get("workflow") or {}).get("parallel_services") or {}).get("checkpoint") or {}
                exclusions = tuple(settings.get("exclusions") or shared_checkpoint.DEFAULT_EXCLUSIONS)
                limits = (
                    int(settings.get("max_file_bytes", shared_checkpoint.DEFAULT_MAX_FILE_BYTES)),
                    int(settings.get("max_total_bytes", shared_checkpoint.DEFAULT_MAX_TOTAL_BYTES)),
                )
                if (exclusions, limits) not in restored_for:
                    restored = shared_checkpoint.restore_for_resource(
                        authority,
                        authority.read(RESOURCE),
                        RESOURCE,
                        self.tmp,
                        worktree_root=self.tmp / f"worktree-{len(restored_for)}",
                        exclusions=exclusions,
                        max_file_bytes=limits[0],
                        max_total_bytes=limits[1],
                    )
                    self.assertIsNotNone(restored, "nothing was restored")
                    self.assertEqual((restored.worktree / "file.txt").read_text(encoding="utf-8"), "working change\n")
                    restored_for[(exclusions, limits)] = restored
            except Exception as exc:  # noqa: BLE001 -- the sweep reports every blocked leaf, not only the first
                failures[label] = f"{type(exc).__name__}: {exc}"

        unexpected = {label: why for label, why in failures.items() if label not in EXPECTED_BLOCKS}
        self.assertEqual(unexpected, {}, f"{len(sweep)} leaves swept; these stop a resume and are not listed")
        stale = sorted(label for label in EXPECTED_BLOCKS if label not in failures)
        self.assertEqual(stale, [], "listed in EXPECTED_BLOCKS but no longer blocks a resume")


if __name__ == "__main__":
    unittest.main()
