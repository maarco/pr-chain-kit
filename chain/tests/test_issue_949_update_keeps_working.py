"""#949: an update stops no work: the loop goes on as the new release at once, and its running jobs come along.

The restart is a real one: a process with a running child replaces itself by `exec`, as the loop does."""
import fixture_config  # noqa: I001

import importlib
import importlib.machinery
import importlib.util
import json
import os
import subprocess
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

LOAD = f"""
import importlib.machinery, importlib.util, json, pathlib, subprocess, sys, time, types
loader = importlib.machinery.SourceFileLoader("loop949", {str(ROOT / "bin/pr-chain-loop")!r})
loop = importlib.util.module_from_spec(importlib.util.spec_from_loader("loop949", loader))
loader.exec_module(loop)
"""
OLD = LOAD + """
root, log = map(pathlib.Path, sys.argv[1:])
job = "import pathlib, sys, time; marker = pathlib.Path(sys.argv[1]);\\nwhile not marker.exists(): time.sleep(0.01)\\nprint('RESULT: IDLE'); raise SystemExit(3)"
child = subprocess.Popen([sys.executable, "-c", job, str(log.with_suffix(".go"))], stdout=open(log, "a"))
loop.UPDATE_ROOT, loop.UPDATE_RELEASE = root, root / "releases" / "v0.1.0"
loop.UPDATE_MODULE = types.SimpleNamespace(loop_restart_target=lambda *_: root / "releases" / "v0.2.0", unregister_loop=lambda *_: None)
try:
    loop._reexec_if_selected(running={"auto1": [child, log, 7]})
finally:
    log.with_suffix(".go").touch()
print("no restart")
"""
NEW = LOAD + """
running = loop.jobs_from_before()
(job, log, pos), = running.values()
first = job.poll()
log.with_suffix(".go").touch()
while job.poll() is None:
    time.sleep(0.05)
import os
print(json.dumps([list(running), first, job.returncode, pos, loop.last_result(log, pos), loop.HANDOVER in os.environ]))
"""


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class UpdateKeepsWorking(unittest.TestCase):
    def folder(self):
        scratch = tempfile.TemporaryDirectory(prefix="pr-chain-949-")
        self.addCleanup(scratch.cleanup)
        return Path(scratch.name).resolve()

    def managed(self):
        """A managed install with the releases v0.1.0 (in use) and v0.2.0."""
        root = self.folder()
        for folder in ("releases/v0.1.0", "releases/v0.2.0", "state", "bin"):
            (root / folder).mkdir(parents=True)
        (root / "bin" / "pr-chain").write_text("")
        (root / "current").symlink_to(root / "releases" / "v0.1.0")
        return root

    def test_a_running_job_comes_along_when_the_loop_restarts(self):
        root = self.folder()
        entry = root / "releases" / "v0.2.0" / "bin" / "pr-chain-loop"
        entry.parent.mkdir(parents=True)
        entry.write_text(NEW)
        (root / "old.py").write_text(OLD)
        (root / "job.log").write_text("before\n")
        env = {**os.environ, "KIT_WORK": str(root / "work"), "PR_CHAIN_WT_ROOT": str(root / "wt"), "KIT_REPO": "org/app"}
        run = subprocess.run([sys.executable, "-B", str(root / "old.py"), str(root), str(root / "job.log")],
                             capture_output=True, text=True, env=env, timeout=60, check=False)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(json.loads(run.stdout.splitlines()[-1]), [["auto1"], None, 3, 7, "IDLE", False])

    def test_the_loop_restarts_while_a_job_still_runs(self):
        root = self.managed()
        work, new = root / "work", root / "releases" / "v0.2.0"
        work.mkdir()
        (root / "board.json").write_text('{"threads": 2}\n')
        with patch.dict(os.environ, {"KIT_WORK": str(work), "PR_CHAIN_WT_ROOT": str(root / "wt"), "KIT_REPO": "org/app"}):
            loop = load("loop949_main", ROOT / "bin/pr-chain-loop")
        loop.WORK, loop.CFG, loop.UPDATE_ROOT, loop.UPDATE_RELEASE = work, root / "board.json", root, root / "releases" / "v0.1.0"
        loop.UPDATE_MODULE = types.SimpleNamespace(**{name: getattr(updates, name) for name in dir(updates)})
        loop.UPDATE_MODULE.maybe_check = lambda *_a, **_k: None
        loop.UPDATE_MODULE.status = lambda *_a, **_k: {}
        loop.poll_budget, loop.start_pause, loop.backoff_until = lambda: None, lambda: 0, lambda _slot: 0
        loop.chains_out = lambda: 1
        loop.time = types.SimpleNamespace(**{**vars(loop.time), "sleep": lambda _s: None})
        laps = []

        def nap(_seconds):  # another repository's loop switches the release after the first lap
            laps.append(1)
            (root / "current").unlink()
            (root / "current").symlink_to(new)
            loop.STOP = types.SimpleNamespace(exists=lambda: len(laps) > 3)

        class Restarted(Exception):
            pass

        def execv(_python, argv):
            raise Restarted(argv[-1], os.environ.get("PR_CHAIN_LOOP_JOBS"))

        loop.nap = nap
        loop.spawn_logged = lambda log, *_args: (types.SimpleNamespace(poll=lambda: None, pid=4711, returncode=None), 5)
        with patch.object(os, "execv", execv), patch.dict(os.environ), patch("builtins.print"), self.assertRaises(Restarted) as end:
            loop.main()
        entry, jobs = end.exception.args
        self.assertEqual(entry, str(new / "bin" / "pr-chain-loop"))
        self.assertEqual(len(laps), 1, "it restarts on the next lap")
        self.assertEqual(json.loads(jobs)["auto1"], [4711, str(work / "logs" / "run-auto1.log"), 5])

    def request(self, by):
        """An update asked for by `by`, with two jobs running; returns the outcome and the release in use."""
        root = self.managed()
        (root / "state" / "upgrade-request.json").write_text(json.dumps(
            {"target_version": "v0.2.0", "state": "draining", "requested_by": by, "repo_slug": "org/app"}))
        updates.register_loop(root, pid=os.getpid(), slug="org/app", release="v0.1.0", active_chains=2, draining=True, pr=[1, 2])
        with patch.object(updates, "_validate_files"), patch.object(
                updates, "_activate_and_validate", side_effect=lambda r, tag, *_a: updates._activate(r, tag) or "v0.1.0"):
            done = updates.complete_upgrade_if_drained(root, repo_slug="org/app")
        return done["state"], (root / "current").resolve().name

    def test_an_automatic_update_waits_for_no_job(self):
        self.assertEqual(self.request("auto"), ("done", "v0.2.0"))

    def test_an_update_that_a_person_asked_for_still_waits(self):
        self.assertEqual(self.request("board"), ("draining", "v0.1.0"))


if __name__ == "__main__":
    unittest.main()
