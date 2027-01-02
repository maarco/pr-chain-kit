"""The kit config must start a seeded copy of its own board for UI review."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import tomllib
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
HANG = 300  # seconds: only a hang reaches it, also on a busy computer (#837)
config = tomllib.loads((ROOT / "pr-chain.toml").read_text())
script = ROOT / config["ui"]["stack_script"]
assert config["ui"]["enabled"] is True
assert script.is_file(), "kit UI stack script is missing"

with tempfile.TemporaryDirectory(prefix="issue-54-ui-stack-") as temp:
    out = pathlib.Path(temp) / "stack"
    empty_path = pathlib.Path(temp) / "empty-path"
    empty_path.mkdir()
    env = {**os.environ, "HOME": str(pathlib.Path(temp) / "home"), "PATH": str(empty_path)}
    up = subprocess.run([sys.executable, str(script), "up", "--wt", str(ROOT), "--dir", str(out), "--python", sys.executable],
                        check=False, env=env, capture_output=True, text=True, timeout=HANG)
    assert up.returncode == 0, up.stdout + up.stderr
    try:
        url = up.stdout.strip().splitlines()[-1]
        cache = out / "fixture-work" / "board-gh-cache.json"
        assert cache.is_file(), "the stack printed its URL before the board read its PR and issue lists"
        assert {"list:open", "ilist:open"} <= set(json.loads(cache.read_text())), "the first PR and issue reads are not cached"
        for route in ("/", "/prs", "/issues", "/spend", "/config", "/wiki"):
            response = urllib.request.urlopen(url + route, timeout=HANG)
            assert response.status == 200, route
        prs = json.load(urllib.request.urlopen(url + "/api/prs?state=open", timeout=HANG))
        issues = json.load(urllib.request.urlopen(url + "/api/issues?state=open", timeout=HANG))
        assert len(prs["prs"]) == 8 and any(row["chain"] == "AWAIT-HUMAN" for row in prs["prs"])
        assert len(issues["issues"]) == 3
        assert list((out / "fixture-work" / "prs" / "546" / "r1-ui" / "shots").glob("*.png"))
    finally:
        subprocess.run([sys.executable, str(script), "down", "--dir", str(out)], env=env,
                       capture_output=True, text=True, timeout=HANG, check=True)
print("all issue 54 ui stack checks passed")
