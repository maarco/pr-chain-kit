"""#131: signalling an agent's process group must not crash when the group is already exiting.

macOS raises PermissionError (EPERM) from killpg when the group's only member is an exited, unreaped leader; Linux
returns success. procs.kill_group treats that like a vanished group on macOS and still raises on Linux, where EPERM
means a real permission problem. bin/pr-chain's agent timeout path must use it."""
import os
import pathlib
import signal
import subprocess
import sys
import time

root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
import procs

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok: fails.append(name)

def outcome(fn):
    try:
        return ("returned", fn())
    except Exception as e:  # noqa: BLE001  the test reports whatever escapes
        return ("raised", type(e).__name__)

# ---- real group whose only member is an exited, unreaped leader (EPERM on macOS)
p = subprocess.Popen([sys.executable, "-c", "import os; os._exit(0)"], start_new_session=True)
time.sleep(0.5)  # the leader has exited; nobody has reaped it yet
check("zombie-only group: kill_group does not raise", outcome(lambda: procs.kill_group(p.pid, signal.SIGTERM))[0], "returned")
p.wait()
check("reaped group: kill_group reports nothing signalled", procs.kill_group(p.pid, signal.SIGKILL), False)

# ---- a live group is signalled
live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
check("live group: kill_group reports it signalled", procs.kill_group(live.pid, signal.SIGKILL), True)
live.wait(timeout=5)

# ---- simulated EPERM: ignored on macOS, raised on Linux
real_killpg, real_platform = os.killpg, sys.platform
def eperm(pgid, sig):
    raise PermissionError(1, "Operation not permitted")
os.killpg = eperm
try:
    sys.platform = "darwin"
    check("darwin EPERM is treated as a group already gone", outcome(lambda: procs.kill_group(1, signal.SIGTERM)), ("returned", False))
    sys.platform = "linux"
    check("linux EPERM is still raised", outcome(lambda: procs.kill_group(1, signal.SIGTERM)), ("raised", "PermissionError"))
finally:
    os.killpg, sys.platform = real_killpg, real_platform

# ---- bin/pr-chain's agent timeout path goes through the helper, never a bare os.killpg
src = (root / "bin/pr-chain").read_text()
check("bin/pr-chain has no bare os.killpg", src.count("os.killpg("), 0)
check("bin/pr-chain kills a timed-out agent through procs.kill_group", src.count("procs.kill_group(proc.pid"), 2)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall kill_group checks passed")
sys.exit(1 if fails else 0)
