"""Issue #70: bound and serialize chain agent work; tests use child processes and files only."""
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="issue70-safety--"))
atexit.register(shutil.rmtree, TMP, True)


def child_running(pid):
    proc_stat = pathlib.Path(f"/proc/{pid}/stat")
    if proc_stat.exists():
        try:
            return proc_stat.read_text().split(") ", 1)[1][0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


os.environ.update(PR_CHAIN_CONFIG=str(ROOT / "chain/tests/test-config/config.json"), KIT_WORK=str(TMP / "work"),
                  PR_CHAIN_WT_ROOT=str(TMP / "wt"))
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("prchain_issue70", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue70", loader))
loader.exec_module(pc)
pc.WORK.mkdir(parents=True, exist_ok=True)

# The kit default must be bounded; -1 is unlimited and defeats cleanup on a hung agent.
assert pc.LIM["agent_timeout_minutes"] == 60, pc.LIM["agent_timeout_minutes"]

# Timeout must kill descendants as well as the direct agent. The child writes its PID before the agent hangs.
pidfile = TMP / "child.pid"
outdir = TMP / "agent"
pc.runner = lambda model: ("stub", "stub")
pc.AGENT_TIMEOUT = 1.0
startup_delay = float(os.environ.get("PR_CHAIN_TEST_CHILD_DELAY", "0"))
ready_timeout = float(os.environ.get("PR_CHAIN_TEST_READY_TIMEOUT", "30"))
child_code = ("import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
              f"time.sleep({startup_delay!r}); "
              f"open({str(pidfile) + '.tmp'!r},'w').write(str(os.getpid())); "
              f"os.replace({str(pidfile) + '.tmp'!r},{str(pidfile)!r}); time.sleep(60)")
pc.agent_cmd = lambda model, prompt, brief=None: [sys.executable, "-c", (
    f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child_code!r}]); time.sleep(60)"
)]
real_popen = subprocess.Popen
def ready_popen(*args, **kwargs):
    proc = real_popen(*args, **kwargs)
    deadline = time.monotonic() + ready_timeout
    while not pidfile.exists() and time.monotonic() < deadline and proc.poll() is None:
        time.sleep(.01)
    if not pidfile.exists():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        raise AssertionError("agent descendant did not reach readiness")
    return proc

# Start the timeout only after the descendant has installed its SIGTERM handler.
with mock.patch.object(pc.subprocess, "Popen", side_effect=ready_popen):
    result = pc.run_agent("fix", None, TMP / "brief.md", TMP, outdir, 70)
assert result["rc"] == 124, result
child_pid = int(pidfile.read_text())

# If /proc disappears between exists() and read_text(), check whether the PID is still alive.
stat_path = pathlib.Path("/proc/123/stat")
exists = pathlib.Path.exists
for error in (FileNotFoundError, ProcessLookupError):
    with mock.patch.object(pathlib.Path, "exists", lambda path: True if path == stat_path else exists(path)), \
            mock.patch.object(pathlib.Path, "read_text", side_effect=error), \
            mock.patch.object(os, "kill", side_effect=ProcessLookupError) as pid_check:
        assert not child_running(123), f"{error.__name__} for a vanished /proc entry should fall back to a PID check"
        pid_check.assert_called_once_with(123, 0)


deadline = time.monotonic() + 2
while child_running(child_pid) and time.monotonic() < deadline:
    time.sleep(.02)
assert not child_running(child_pid), f"timed-out agent descendant {child_pid} survived"

# Exceptions from the agent call still take the settings tripwire path.
pc.TRIPWIRE_CFG = TMP / "settings.json"
pc.STOPFILE = TMP / "STOP"
pc.TRIPWIRE_CFG.write_text("{}")
real_snapshot, real_damage = pc.cfg_snapshot, pc.cfg_damage
real_popen = pc.subprocess.Popen
pc.cfg_snapshot = lambda: {"before": True}
pc.cfg_damage = lambda before, after: (["settings.api_key"], [])
pc.agent_cmd = lambda *a, **k: ["unused"]
pc.subprocess.Popen = mock.Mock(side_effect=RuntimeError("runner failed"))
try:
    try:
        pc.run_agent("fix", None, TMP / "brief.md", TMP, TMP / "exception-agent", 70)
    except SystemExit as exc:
        assert "TRIPWIRE" in str(exc), exc
    else:
        raise AssertionError("tripwire did not run after agent exception")
finally:
    pc.cfg_snapshot, pc.cfg_damage = real_snapshot, real_damage
    pc.subprocess.Popen = real_popen

# Daily cap is opt-in and fails closed if the ledger is unreadable or lacks token usage.
pc.LIM["daily_token_cap"] = 100
pc.LEDGER.write_text(json.dumps({"ts": pc.now(), "stage": "agent", "tokens": 80}) + "\n")
assert pc.daily_token_usage() == 80
assert pc.check_daily_token_cap() is True
pc.LEDGER.write_text(json.dumps({"ts": pc.now(), "stage": "agent", "tokens": 100}) + "\n")
try:
    pc.check_daily_token_cap()
except SystemExit as exc:
    assert "reached" in str(exc), exc
else:
    raise AssertionError("daily token cap did not refuse a run at the cap")
assert pc.result_tokens({"total_token_usage": {"input_tokens": 12, "output_tokens": 4}}) == 16
assert pc.result_tokens({"usage": {"input_tokens": 2, "output_tokens": 3,
                                    "cache_read_input_tokens": 900}}) == 905
pc.LEDGER.write_text("not json\n")
try:
    pc.check_daily_token_cap()
except SystemExit as exc:
    assert "usage" in str(exc).lower(), exc
else:
    raise AssertionError("daily token cap did not fail closed on an unreadable ledger")

# Two simultaneous claimers serialize on the OS lock and exactly one owns the PR claim.
pc.release(70)
claim_dir = pc.CLAIMS / "701"
claim_dir.mkdir(parents=True)
(claim_dir / "pid").write_text("999999999")
gate, ready = TMP / "go", [TMP / "ready-0", TMP / "ready-1"]
done = TMP / "claim-done"
claim_code = (
    "import importlib.machinery,importlib.util,os,pathlib,sys,time; "
    f"root=pathlib.Path({str(ROOT)!r}); work=pathlib.Path({str(pc.WORK)!r}); "
    f"gate=pathlib.Path({str(gate)!r}); done=pathlib.Path({str(done)!r}); ready=pathlib.Path(sys.argv[1]); "
    "os.environ.update(PR_CHAIN_CONFIG=str(root/'chain/tests/test-config/config.json'), KIT_WORK=str(work), "
    f"PR_CHAIN_WT_ROOT={str(pc.WT_ROOT)!r}); sys.path.insert(0,str(root/'chain')); "
    "l=importlib.machinery.SourceFileLoader('claimpc',str(root/'bin/pr-chain')); "
    "m=importlib.util.module_from_spec(importlib.util.spec_from_loader('claimpc',l)); l.exec_module(m); "
    "ready.write_text('1'); "
    "exec(\"while not gate.exists(): time.sleep(.005)\"); "
    "claimed=int(m.claim(701)); pathlib.Path(sys.argv[1] + '.result').write_text(str(claimed)); "
    "print(claimed,flush=True); "
    "exec(\"while not done.exists(): time.sleep(.005)\")"
)
child_home = TMP / "home"
child_home.mkdir()
child_env = dict(os.environ, HOME=str(child_home))
workers = [subprocess.Popen([sys.executable, "-c", claim_code, str(p)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=child_env) for p in ready]
deadline = time.monotonic() + 30
while not all(p.exists() for p in ready) and time.monotonic() < deadline:
    time.sleep(.01)
assert all(p.exists() for p in ready), "claimers did not reach barrier"
gate.write_text("go")
# The winner stays alive until both answered; a claim whose owner exited is rightly taken over.
results = [pathlib.Path(f"{p}.result") for p in ready]
deadline = time.monotonic() + 10
while not all(r.exists() and r.read_text() for r in results) and time.monotonic() < deadline:
    time.sleep(.01)
finished = all(r.exists() and r.read_text() for r in results)
done.write_text("done")
outputs = [w.communicate(timeout=10) for w in workers]
assert finished, outputs
assert all(w.returncode == 0 for w in workers), outputs
assert sorted(int(out.strip()) for out, _ in outputs) == [0, 1], outputs
assert sorted(int(r.read_text()) for r in results) == [0, 1], outputs
pc.release(701)

print("PASS")
