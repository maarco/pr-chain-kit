"""The board's Upgrading banner waits only while the board runs an older release than the installed one (#323).
After a finished upgrade the status stays "updated"; with running == installed the banner must clear."""
import json
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
js = (ROOT / "chain/board/upgrade.js").read_text()
m = re.search(r"const awaitingRestart = (d => .*?\)\)\));", js, re.DOTALL)
assert m, "upgrade.js must define awaitingRestart(d)"
assert js.count("awaitingRestart(d)") >= 2, "the banner and the restart watch must both use awaitingRestart"
node = shutil.which("node")
if not node:
    print("skip: node not installed; awaitingRestart is defined and used")
    sys.exit(0)

cases = [
    ({"status": "updated", "running_version": "v0.1.2", "installed_version": "v0.1.2", "restart_pending": False}, False),
    ({"status": "updated", "running_version": "v0.1.0", "installed_version": "v0.1.2", "restart_pending": False}, True),
    ({"status": "updated", "running_version": "v0.1.2", "installed_version": "v0.1.2", "restart_pending": True}, True),
    ({"status": "activating", "running_version": "v0.1.0", "installed_version": "v0.1.0"}, True),
    ({"status": "available", "running_version": "v0.1.0", "installed_version": "v0.1.0"}, False),
    (None, False),
]
prog = f"const f = {m.group(1)}; console.log(JSON.stringify({json.dumps([c for c, _ in cases])}.map(f)));"
got = json.loads(subprocess.run([node, "-e", prog], check=True, capture_output=True, text=True).stdout)
want = [w for _, w in cases]
assert got == want, (got, want)
print("upgrade banner restart checks passed")
