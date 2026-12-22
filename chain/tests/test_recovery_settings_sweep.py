"""Every shared setting can change without stopping a resume or a batch landing.

The work is saved once through the real SharedAuthority on a local git remote, with the config version the chain saves
for the loaded manifest. The manifest is then changed in groups, and each group reads the same saved checkpoint through
the two real read paths: the resume read (shared_steps._read_remote_checkpoint) and the batch landing read
(shared_checkpoint.restore_for_resource with the settings shared_steps._restore passes). The groups are every setting
at once, each top-level section at once, and each key directly below a section at once. A replacement is a valid value
of the same type, and the loader's own validators must accept the mutated sections before the reads run. Nothing is
stubbed. The restore depends only on the checkpoint settings (exclusions and size limits), so each distinct pair is
restored once and reused, as the landing path would read the same bytes.
"""

import copy
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import fixture_config
import shared_checkpoint
import shared_config
import shared_steps
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority
from test_shared_checkpoint import git, make_remote_repo

RESOURCE = ResourceIdentity("example/project", ResourceKind.PR, 7)
TARGET_SECONDS = 60  # the sweep must finish inside this in CI


def leaves(value, path=()):
    if isinstance(value, dict) and value:
        for key in sorted(value):
            yield from leaves(value[key], path + (key,))
    else:
        yield path, value


def replacement(value, path=()):
    """A different value of the same type. The suffix names the leaf, so two lists never gain the same entry."""
    tag = "-".join(path) or "changed"
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, float):
        return value + 1.0
    if isinstance(value, str):
        return f"{value}-{tag}"
    if isinstance(value, list):
        return value + [f"changed-{tag}"]
    if isinstance(value, dict):
        return {**value, "changed": True}
    return f"changed-{tag}"  # None


# Leaves the loader checks against a set of allowed values. A plain suffix would fail its check (for example the
# registry ref must stay under refs/heads/pr-chain-discovery/ or be the state ref), so these get a value it accepts.
LOADER_VALUES = {
    ("environments", ("discovery", "registry", "ref")): "refs/heads/pr-chain-discovery/environments-changed",
    ("environments", ("discovery", "registry", "file")): "environments-changed.json",
}


def valid_value(section, path, old):
    if section == "models" and isinstance(old, str) and old.startswith("cmd:"):
        return "model-changed"  # a cmd: reference must name a defined command; a plain model name is valid
    return LOADER_VALUES.get((section, path), replacement(old, path))


def mutate(manifest, group):
    """A copy of the manifest with every leaf of the group changed at once."""
    mutated = copy.deepcopy(manifest)
    for section, path in group:
        if not path:
            mutated[section] = replacement(mutated[section])
            continue
        node = mutated[section]
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = valid_value(section, path, node[path[-1]])
    return mutated


def loader_accepts(mutated):
    """The loader's own checks on the sections it validates. A replacement it rejects is not a valid setting."""
    shared_config.validate_environments(mutated["environments"])
    shared_config.validate_models(mutated["models"])
    shared_config.validate_workflow(mutated["workflow"])


def ctx_for(config, authority, work):
    return types.SimpleNamespace(
        pc=types.SimpleNamespace(log=lambda *_a, **_k: None, WORK=work, WT_ROOT=work),
        shared=types.SimpleNamespace(config=config, workflow=config.get("workflow") or {}, authority=authority,
                                     restored_state={}),
        why="",
    )


class SettingsSweep(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)

    def test_every_setting_changes_without_stopping_a_resume_or_a_landing(self):
        started = time.monotonic()
        manifest, _paths, _prompts, _guide = shared_config.load_manifest(fixture_config.make())
        # The checkpoint version hashes the prompt bytes the loader found; the test loads the same files.
        prompt_files = {(name if name.endswith('.md') else name + '.md'): path for name, path in _prompts.items()}
        self.enterContext(mock.patch.object(shared_steps.config, 'SHARED_PROMPTS', prompt_files, create=True))
        sections = sorted(shared_config.SECTIONS)
        self.assertTrue(set(sections) <= set(manifest), "the loaded manifest lacks a shared section")
        all_leaves, unswept = [], {}
        for section in sections:
            working = copy.deepcopy(manifest[section])
            probe = {**manifest, section: working}
            for path, _value in leaves(manifest[section]):
                if not path:
                    all_leaves.append((section, path))
                    continue
                node = working
                for key in path[:-1]:
                    node = node[key]
                original = node[path[-1]]
                node[path[-1]] = valid_value(section, path, original)
                try:
                    loader_accepts(probe)
                    all_leaves.append((section, path))
                except Exception as exc:  # noqa: BLE001 -- the loader's own message is the reason
                    unswept[f"{section}.{'.'.join(path)}"] = f"{type(exc).__name__}: {exc}"
                finally:
                    node[path[-1]] = original
        # The loader's graph checks reject any single change to a workflow route, step or end-state flag. Those
        # settings are reported, not swept. A rejection anywhere else is a failure.
        self.assertEqual({label.split(".")[0] for label in unswept} - {"workflow"}, set(),
                         "the loader rejects a single change outside the workflow graph")
        print(f"unswept (the loader rejects any single change): {len(unswept)}", file=sys.stderr, flush=True)
        self.assertGreater(len(all_leaves), 50, "the sweep must cover the real manifest, not a stub")

        groups = [("every setting", all_leaves)]
        for sec in sections:
            groups.append((sec, [leaf for leaf in all_leaves if leaf[0] == sec]))
            if isinstance(manifest[sec], dict):
                for key in sorted(manifest[sec]):
                    groups.append((f"{sec}.{key}", [leaf for leaf in all_leaves
                                                     if leaf[0] == sec and leaf[1][:1] == (key,)]))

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
            config_version=shared_steps.checkpoint_config_version(manifest),
        )
        published = shared_checkpoint.publish_checkpoint(
            authority,
            RESOURCE,
            saved,
            checkpoint_ref=shared_checkpoint.checkpoint_ref_for(RESOURCE, owner.record.generation, owner.record.run_id),
            expected_checkpoint_oid=None,
        )
        self.assertEqual(published.status, "confirmed", published.detail)

        restored_for, failures = {}, {}
        for label, group in groups:
            try:
                mutated = mutate(manifest, group)
                loader_accepts(mutated)
                remote_state = shared_steps._read_remote_checkpoint(
                    ctx_for(mutated, authority, self.tmp / "work"), RESOURCE)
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
            except Exception as exc:  # noqa: BLE001 -- every blocked group is reported, not only the first
                failures[label] = f"{type(exc).__name__}: {exc}"

        elapsed = time.monotonic() - started
        print(f"sweep: {len(all_leaves)} settings in {len(groups)} groups, {elapsed:.1f}s", file=sys.stderr, flush=True)
        if failures:
            print("blocked: " + ", ".join(sorted(failures)), file=sys.stderr, flush=True)
        self.assertEqual(failures, {}, f"{len(all_leaves)} settings in {len(groups)} groups; these stop a step")
        self.assertLess(elapsed, TARGET_SECONDS, "the sweep must stay under the CI target")


if __name__ == "__main__":
    unittest.main()
