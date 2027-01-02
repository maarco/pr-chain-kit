"""#131: signalling an agent's process group must not crash when the group is already exiting.

macOS raises PermissionError (EPERM) from killpg when the group's only member is an exited, unreaped leader; Linux
returns success. procs.kill_group treats that like a vanished group on macOS and still raises on Linux, where EPERM
means a real permission problem. bin/pr-chain's agent timeout path must use it."""
import ast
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
live.wait(timeout=120)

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
tree = ast.parse(src)
# the agent timeout path is in _run_shared_agent now; the local launcher's two paths went with local mode
run_agent = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_shared_agent")
timeouts = []
for node in ast.walk(run_agent):
    if not (isinstance(node, ast.ExceptHandler) and isinstance(node.type, ast.Attribute)
            and node.type.attr == "TimeoutExpired"):
        continue
    signals = sorted(call.args[1].attr for call in ast.walk(node) if isinstance(call, ast.Call)
                     and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                     and call.func.value.id == "procs" and call.func.attr == "kill_group"
                     and len(call.args) > 1 and isinstance(call.args[1], ast.Attribute))
    if signals:
        timeouts.append(signals)
check("both bin/pr-chain timeout paths use procs.kill_group", timeouts,
      [["SIGKILL", "SIGTERM"]])

print("\nFAILED: " + ", ".join(fails) if fails else "\nall kill_group checks passed")
sys.exit(1 if fails else 0)
