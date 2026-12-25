"""#363: upgrade drains keep the loop's resume pass available."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load_loop(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class UpgradeDrainResumeTests(unittest.TestCase):
    def test_loop_launches_resume_while_drain_is_waiting(self):
        with tempfile.TemporaryDirectory(prefix="upgrade-drain-resume-") as directory:
            root = Path(directory)
            work = root / "work"
            config_path = fixture_config.path()
            with patch.dict(os.environ, {
                "PR_CHAIN_CONFIG": config_path,
                "KIT_WORK": str(work),
                "PR_CHAIN_WT_ROOT": str(root / "worktrees"),
                "KIT_REPO": "org/app",
            }):
                loop = load_loop("upgrade_drain_loop_resume", ROOT / "bin/pr-chain-loop")

            work.mkdir(parents=True, exist_ok=True)
            board_config = root / "board-config.json"
            board_config.write_text('{"threads": 1}\n', encoding="utf-8")
            stop = types.SimpleNamespace(stopped=False)
            stop.exists = lambda: stop.stopped
            started = []
            registered = []

            class Updates:
                def maybe_check(self, *_args, **_kwargs):
                    pass

                def status(self, *_args, **_kwargs):
                    return {"status": "draining"}

                def is_draining(self, *_args, **_kwargs):
                    return {"target_version": "v0.2.0"}

                def register_loop(self, *_args, **_kwargs):
                    registered.append(_kwargs)

                def complete_upgrade_if_drained(self, *_args, **_kwargs):
                    return {"state": "draining", "active_chains": 1}

                def unregister_loop(self, *_args, **_kwargs):
                    pass

            loop.WORK = work
            loop.CFG = board_config
            loop.STOP = stop
            loop.UPDATE_ROOT = root / "managed"
            loop.UPDATE_MODULE = Updates()
            loop.shared_activity = types.SimpleNamespace(live_runs=lambda _work: iter([
                {"kind": "pr", "number": 123, "pid": 101},
                {"kind": "issue", "number": 456, "pid": 101},
                {"kind": "pr", "number": 789, "pid": 101},
                {"kind": "pr", "number": 987, "pid": 202},
            ]))
            loop.process_repo = lambda pid: {101: "org/app", 202: "org/long"}[pid]
            loop.poll_budget = lambda: None
            loop.chains_out = lambda: 1
            loop._reexec_if_selected = lambda **_kwargs: None
            loop.start_pause = lambda: 0
            loop.backoff_until = lambda _slot: 0
            loop.nap = lambda _seconds: setattr(stop, "stopped", True)

            def spawn(_log, *args, **kwargs):
                if kwargs.get("allow_during_drain"):  # the real one refuses every other start while an upgrade waits
                    started.append(args)
                return types.SimpleNamespace(poll=lambda: None), 0

            loop.spawn_logged_current = spawn
            loop.main()
            self.assertEqual(started, [("resume",), ("batch-step",)], "a waiting upgrade must not stop approved PRs from landing")
            self.assertEqual(registered[0].get("pr"), [123, 789])


if __name__ == "__main__":
    unittest.main()
