#!/usr/bin/env python3
"""pr-chain-loop: a chain's output lands in its own run log, and `ended` reports only that run's RESULT.
No agents, no gh: the chain is a stub script in a scratch folder."""
import fixture_config  # noqa: E402,I001
import atexit, importlib.machinery, importlib.util, json, pathlib, shutil, tempfile
import os as _os, pathlib as _pl, tempfile as _tf
from unittest.mock import patch
_os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
_os.environ.setdefault("KIT_WORK", _tf.mkdtemp(prefix="kitwork--prc"))

tmp = pathlib.Path(tempfile.mkdtemp(prefix="loop--prc"))
atexit.register(shutil.rmtree, tmp, True)

src = pathlib.Path(__file__).resolve().parents[2] / "bin/pr-chain-loop"
loader = importlib.machinery.SourceFileLoader("prloop", str(src))
loop = importlib.util.module_from_spec(importlib.util.spec_from_loader("prloop", loader))
loader.exec_module(loop)
loop.WORK = tmp
stub = tmp / "stub-chain"
stub.write_text("import sys\nprint('[00:00:01] #5 review PASS', flush=True)\n"
                "if sys.argv[1] == 'run':\n    print('RESULT: READY')\nsys.exit(0 if sys.argv[1] == 'run' else 3)\n")
loop.CHAIN = str(stub)

log = tmp / "logs" / "run-5.log"
log.parent.mkdir(parents=True)
log.write_text("[23:59:00] #5 an earlier run\nRESULT: NEEDS-HUMAN\n")

p, pos = loop.spawn_logged(log, "run", "5", "--land")
p.wait()
got = loop.ended(5, p, log, pos)
assert got == "READY", got  # the earlier run's NEEDS-HUMAN in the same file is not this run's result
text = log.read_text()
assert "an earlier run" in text and "#5 review PASS" in text, text  # appended, not overwritten

(tmp / "prs" / "5").mkdir(parents=True)
(tmp / "prs" / "5" / "STATE.json").write_text(json.dumps({"status": "READY", "why": "review PASS + audit PASS at abc12345"}))
got = loop.ended(5, p, log, pos)
assert got == "READY: review PASS + audit PASS at abc12345", got

p, pos = loop.spawn_logged(log, "crash", "5")  # a chain that dies without a RESULT line
p.wait()
got = loop.ended(5, p, log, pos)
assert got.startswith("with no result line (exit 3;"), got

# one host, several repos: a loop counts only its own repo's chains (and untagged hand runs, which may be its own)
me = loop.CONF.slug
assert loop.ours(f"python3 -B /k/bin/pr-chain run 5 --land --repo {me}")
assert not loop.ours("python3 -B /k/bin/pr-chain run 5 --land --repo someone/else")
assert loop.ours("python3 -B /k/bin/pr-chain run 5 --land")
assert not loop.ours("python3 -B /k/bin/pr-chain pick --repo " + me)
assert loop.TAG == ("--repo", me)

sample = ("101 python3 /k/bin/pr-chain run 5\n"
          "102 python3 /k/bin/pr-chain run 6\n"
          f"103 python3 /k/bin/pr-chain run 7 --repo {me}\n")
with patch.object(loop.subprocess, "run", return_value=type("Result", (), {"stdout": sample})()), \
        patch.object(loop, "process_repo", side_effect=lambda pid: {101: "someone/else", 102: None}[pid]):
    assert loop.chains_out() == 2

# A manual process can load the repo from the per-user config without PR_CHAIN_CONFIG.
manual_home = tmp / "manual-home"
manual_config = manual_home / ".config" / "pr-chain"
manual_config.mkdir(parents=True)
manual_settings = json.loads((_pl.Path(__file__).resolve().parent / "test-settings.json").read_text(encoding="utf-8"))
manual_settings["repo"]["slug"] = "someone/else"
shutil.copytree(_pl.Path(fixture_config.make(manual_settings)).parent, manual_config / "config")
manual_script = tmp / "manual-kit" / "bin" / "pr-chain"
manual_script.parent.mkdir(parents=True)
manual_script.write_text(
    f"import sys,time\nsys.path.insert(0, {str(_pl.Path(__file__).resolve().parents[2] / 'chain')!r})\n"
    "import config\nconfig.ensure_standalone()\nconfig.kit_env_defaults()\ntime.sleep(30)\n"
)
manual_env = {"HOME": str(manual_home), "XDG_CONFIG_HOME": str(manual_home / ".config"), "PATH": _os.environ["PATH"]}
manual = loop.subprocess.Popen([loop.sys.executable, "-B", str(manual_script), "run", "6"], env=manual_env)
try:
    loop.time.sleep(0.2)
    manual_ps = f"{manual.pid} python3 -B {manual_script} run 6\n"
    with patch.object(loop.subprocess, "run", return_value=type("Result", (), {"stdout": manual_ps})()):
        # Without Linux /proc the loop cannot inspect this process and must
        # conservatively count it; this includes macOS.
        expected = 0 if _pl.Path("/proc/self/environ").exists() else 1
        assert loop.chains_out() == expected
finally:
    manual.kill()
    manual.wait()


def test_due_interval_does_not_launch_another_live_steward():
    class Live:
        returncode = None

        def poll(self):
            return None

    with _tf.TemporaryDirectory() as folder:
        old_work, old_stop = loop.WORK, loop.STOP
        old_interval = loop.CONF.steward["interval_hours"]
        loop.WORK = _pl.Path(folder)
        loop.STOP = loop.WORK / "STOP"
        loop.CONF.steward["interval_hours"] = 1e-10
        launched, naps = [], []

        def spawn(_log, *args, **_kwargs):
            launched.append(args)
            return Live(), 0

        def nap(_seconds):
            naps.append(None)
            if len(naps) == 2:
                loop.STOP.touch()

        try:
            with patch.object(loop, "threads", return_value=4), \
                    patch.object(loop, "poll_budget"), \
                    patch.object(loop, "resume_slot", return_value=None), \
                    patch.object(loop, "auto_slot", return_value=None), \
                    patch.object(loop, "chains_out", side_effect=lambda: sum(
                        args[0] != "batch-step" for args in launched
                    )), \
                    patch.object(loop, "start_pause", return_value=0), \
                    patch.object(loop, "_reexec_if_selected"), \
                    patch.object(loop, "spawn_logged_current", side_effect=spawn), \
                    patch.object(loop, "nap", side_effect=nap), \
                    patch.object(loop.steward, "is_due", return_value=True):
                loop.main()
            steward_launches = [args for args in launched if args[0] == "steward"]
            assert len(steward_launches) == 1, (
                f"launched {len(steward_launches)} steward processes while the first was still live"
            )
        finally:
            loop.WORK, loop.STOP = old_work, old_stop
            loop.CONF.steward["interval_hours"] = old_interval


def test_new_work_during_idle_backoff_blocks_steward():
    class Child:
        def __init__(self, args, pending):
            self.args, self.pending = args, pending

        def poll(self):
            if self.args[0] == "auto":
                self.pending[0] = True
            return 0

    with _tf.TemporaryDirectory() as folder:
        old_work, old_stop = loop.WORK, loop.STOP
        old_interval = loop.CONF.steward["interval_hours"]
        loop.WORK = _pl.Path(folder)
        loop.STOP = loop.WORK / "STOP"
        loop.CONF.steward["interval_hours"] = 1e-10
        launched, naps, pending_work = [], [0], [False]

        def spawn(_log, *args, **_kwargs):
            launched.append(args)
            return Child(args, pending_work), 0

        def nap(_seconds):
            naps[0] += 1
            if naps[0] == 2:
                loop.STOP.touch()

        try:
            with patch.object(loop, "threads", return_value=1), \
                    patch.object(loop, "poll_budget"), \
                    patch.object(loop, "resume_slot", return_value=None), \
                    patch.object(loop, "auto_slot", return_value="auto1"), \
                    patch.object(loop, "chains_out", return_value=0), \
                    patch.object(loop, "start_pause", return_value=0), \
                    patch.object(loop, "spawn_logged_current", side_effect=spawn), \
                    patch.object(loop, "slot_ended"), \
                    patch.object(loop, "ended", return_value="IDLE"), \
                    patch.object(loop, "last_result", return_value="IDLE"), \
                    patch.object(loop, "built_nothing", return_value=True), \
                    patch.object(loop, "_reexec_if_selected"), \
                    patch.object(loop, "nap", side_effect=nap), \
                    patch.object(loop.time, "time", return_value=1000), \
                    patch.object(loop.time, "sleep"), \
                    patch.object(loop.steward, "is_due", return_value=True):
                loop.main()
            assert pending_work[0], "the probe must create queued work after the empty auto scan"
            assert not any(args[0] == "steward" for args in launched), (
                f"steward launched while queued work waited for the only slot: {launched}"
            )
        finally:
            loop.WORK, loop.STOP = old_work, old_stop
            loop.CONF.steward["interval_hours"] = old_interval


def test_due_steward_runs_after_empty_post_backoff_auto_recheck():
    class Child:
        def __init__(self, args, pending):
            self.args, self.pending = args, pending

        def poll(self):
            if self.args[0] == "auto":
                self.pending[0] = True
            return 0

    with _tf.TemporaryDirectory() as folder:
        old_work, old_stop = loop.WORK, loop.STOP
        old_interval = loop.CONF.steward["interval_hours"]
        loop.WORK = _pl.Path(folder)
        loop.STOP = loop.WORK / "STOP"
        loop.CONF.steward["interval_hours"] = 1e-10
        launched, naps, pending_work, clock = [], [0], [False], [1000.0]

        def spawn(_log, *args, **_kwargs):
            launched.append(args)
            return Child(args, pending_work), 0

        def nap(_seconds):
            naps[0] += 1
            clock[0] = {1: 1010.0, 2: 1030.0, 3: 1040.0}.get(naps[0], clock[0])
            if naps[0] == 4:
                loop.STOP.touch()

        try:
            with patch.object(loop, "threads", return_value=1), \
                    patch.object(loop, "poll_budget"), \
                    patch.object(loop, "resume_slot", return_value=None), \
                    patch.object(loop, "auto_slot", return_value="auto1"), \
                    patch.object(loop, "chains_out", return_value=0), \
                    patch.object(loop, "start_pause", return_value=0), \
                    patch.object(loop, "spawn_logged_current", side_effect=spawn), \
                    patch.object(loop, "slot_ended"), \
                    patch.object(loop, "ended", return_value="IDLE"), \
                    patch.object(loop, "last_result", return_value="IDLE"), \
                    patch.object(loop, "built_nothing", return_value=True), \
                    patch.object(loop, "_reexec_if_selected"), \
                    patch.object(loop, "nap", side_effect=nap), \
                    patch.object(loop.time, "time", side_effect=lambda: clock[0]), \
                    patch.object(loop.time, "sleep"), \
                    patch.object(loop.steward, "is_due", return_value=True):
                loop.main()
            autos = [i for i, args in enumerate(launched) if args[0] == "auto"]
            stewards = [i for i, args in enumerate(launched) if args[0] == "steward"]
            assert pending_work[0], "the probe must create queued work after the empty auto scan"
            assert len(autos) >= 2, f"expected a post-backoff queue check: {launched}"
            assert len(stewards) == 1 and autos[-1] < stewards[0], (
                f"expected one steward after the empty queue check: {launched}"
            )
        finally:
            loop.WORK, loop.STOP = old_work, old_stop
            loop.CONF.steward["interval_hours"] = old_interval


test_due_interval_does_not_launch_another_live_steward()
test_new_work_during_idle_backoff_blocks_steward()
test_due_steward_runs_after_empty_post_backoff_auto_recheck()

print("all loop checks passed")
