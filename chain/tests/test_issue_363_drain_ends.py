"""#363: an upgrade that waits for a busy repository comes to an end, although approved pull requests keep landing.

Resume passes last for as long as their reviews and fixers. Two of them overlap, so without a limit one always runs.
"""
import fixture_config  # noqa: I001

import importlib
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
sys.path.insert(0, str(ROOT))
updates = importlib.import_module("pr_chain_kit.updates")


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class DrainEndsTests(unittest.TestCase):
    def drain(self, minutes_waited, pass_minutes=40):
        """Run the real loop on a stand-in clock for two hours of a drain; return the minute of each resume start and of the end."""
        with tempfile.TemporaryDirectory(prefix="drain-ends-") as directory:
            root = Path(directory)
            work = root / "work"
            work.mkdir()
            (root / "board.json").write_text('{"threads": 1}\n', encoding="utf-8")
            with patch.dict(os.environ, {"PR_CHAIN_CONFIG": fixture_config.path(), "KIT_WORK": str(work),
                                         "PR_CHAIN_WT_ROOT": str(root / "wt"), "KIT_REPO": "org/app"}):
                loop = load("drain_ends_loop", ROOT / "bin/pr-chain-loop")
            clock = types.SimpleNamespace(now=1_000_000.0)
            begun = clock.now
            starts, ended = [], []

            class Updates:
                maybe_check = status = register_loop = unregister_loop = lambda self, *_a, **_k: {}

                def is_draining(self, *_a, **_k):
                    return {"target_version": "v0.2.0", "requested_at": begun - minutes_waited * 60}

                def complete_upgrade_if_drained(self, *_a, **_k):
                    ended.append((clock.now - begun) / 60)
                    return {"state": "draining"}

            def spawn(_log, *args, **kwargs):
                if not kwargs.get("allow_during_drain"):
                    return None
                end = clock.now + (pass_minutes if args[0] == "resume" else 0.2) * 60
                if args[0] == "resume":
                    starts.append((clock.now - begun) / 60)
                return types.SimpleNamespace(poll=lambda: 0 if clock.now >= end else None, returncode=0, pid=1), 0

            def nap(seconds):
                clock.now += seconds

            loop.WORK, loop.CFG, loop.UPDATE_ROOT, loop.UPDATE_MODULE = work, root / "board.json", root, Updates()
            loop.STOP = types.SimpleNamespace(exists=lambda: bool(ended) or clock.now > begun + 7200)
            loop.time = types.SimpleNamespace(time=lambda: clock.now, sleep=nap, strftime=lambda *_a: "00:00:00",
                                              localtime=lambda *_a: None, monotonic=lambda: clock.now)
            loop.shared_activity = types.SimpleNamespace(live_runs=lambda _work: iter(()), is_looking=lambda *_: False)
            loop.nap, loop.poll_budget = nap, lambda: None
            loop.chains_out = lambda: 1 if clock.now < begun + 60 else 0  # one other job still runs for a minute
            loop._reexec_if_selected = lambda **_k: None
            loop.start_pause, loop.backoff_until, loop.slot_ended = lambda: 0, lambda _slot: 0, lambda *_a: None
            loop.spawn_logged_current = spawn
            with patch("builtins.print"):
                loop.main()
            return starts, ended

    def test_a_repository_with_long_passes_reaches_the_upgrade(self):
        starts, ended = self.drain(minutes_waited=0)
        self.assertTrue(starts, "approved pull requests keep landing at the start of the drain")
        self.assertLess(max(starts), 20.1, "no new pass starts after the limit")
        self.assertTrue(ended, "the drain never found the repository without a running pass")
        self.assertLess(ended[0], 65)

    def test_an_old_drain_starts_no_pass_at_all(self):
        starts, ended = self.drain(minutes_waited=21)
        self.assertEqual(starts, [])
        self.assertTrue(ended)

    def test_no_new_pass_starts_at_the_drain_limit(self):
        starts, ended = self.drain(minutes_waited=0, pass_minutes=20)
        self.assertLess(max(starts), 20, f"a resume pass started at the limit: {starts}; drain ended at {ended}")

    def test_a_running_pass_ends_between_two_pull_requests_when_an_upgrade_waits(self):
        pc = load("drain_ends_pc", ROOT / "bin/pr-chain")
        for waits, expected in ((False, [11, 12, 13]), (True, [11])):
            with self.subTest(upgrade_waits=waits), tempfile.TemporaryDirectory() as tmp:
                work, ran = Path(tmp), []
                files = []
                for number in (11, 12, 13):
                    path = work / "prs" / str(number) / "STATE.json"
                    path.parent.mkdir(parents=True)
                    path.write_text(json.dumps({"status": "WAITING-CI", "head": "a" * 40}))
                    files.append(path)
                with (
                    patch.object(pc, "WORK", work), patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                    patch.object(pc, "pr_state_files", return_value=files), patch.object(pc, "exclusion", return_value=None),
                    patch.object(pc, "pr_info", return_value={"state": "OPEN", "headRefName": "b"}),
                    patch.object(pc.chain_engine.shared_steps, "init"),
                    patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
                    patch.object(pc, "resume_worker_limit", return_value=1),
                    patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                    patch.object(pc, "_run_workflow", side_effect=lambda n, *_a, _ran=ran, **_k: _ran.append(n) or "DONE"),
                    patch.object(pc, "upgrade_waits", return_value=waits, create=True), patch("builtins.print"),
                ):
                    pc.shared_resume_all(types.SimpleNamespace(count=None), workers=1)
                self.assertEqual(ran, expected)

    def test_a_pass_sees_its_own_repository_s_drain_and_a_switched_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            old, new = root / "releases" / "v0.1.0", root / "releases" / "v0.2.0"
            for release in (old, new):
                (release / "pr_chain_kit").mkdir(parents=True)
            for folder in ("state", "bin"):
                (root / folder).mkdir()
            (root / "bin" / "pr-chain").write_text("", encoding="utf-8")
            (root / "current").symlink_to(old)

            def waits(slug, release=old):
                return updates.upgrade_waits(release / "pr_chain_kit", repo_slug=slug)

            self.assertFalse(waits("org/app"))
            (root / "state" / "upgrade-request.json").write_text(json.dumps(
                {"target_version": "v0.2.0", "state": "draining", "repo_slug": "org/app"}))
            self.assertTrue(waits("org/app"))
            self.assertFalse(waits("org/other"), "another repository's drain is not ours")
            (root / "current").unlink()
            (root / "current").symlink_to(new)
            self.assertTrue(waits("org/other"), "the release was switched: this loop restarts once its passes end")
            self.assertFalse(waits("org/other", new))
            self.assertFalse(updates.upgrade_waits(root / "checkout" / "pr_chain_kit", repo_slug="org/app"))


if __name__ == "__main__":
    unittest.main()
