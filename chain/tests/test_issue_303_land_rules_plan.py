"""Landing tolerates only the rules API's plan-gated response."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
head = "a" * 40
plan_message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
fake_gh = f'''#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as calls:
    calls.write(json.dumps(args) + "\\n")
if args[:2] == ["auth", "token"]:
    print("token")
elif args[:2] == ["pr", "view"]:
    print(json.dumps({{"state": "OPEN", "headRefOid": "{head}", "author": {{"login": "author"}},
                      "baseRefName": "main", "statusCheckRollup": []}}))
elif args[0] == "api" and "/rules/branches/" in args[1]:
    print(os.environ["RULE_ERROR"], file=sys.stderr)
    sys.exit(1)
elif args[0] == "api" and "/protection/required_status_checks" in args[1]:
    print(json.dumps({{"contexts": ["classic-ci"], "checks": []}}))
else:
    print("unexpected gh call", file=sys.stderr)
    sys.exit(1)
'''


def land(error):
    with tempfile.TemporaryDirectory(prefix="issue-303-") as directory:
        tmp = pathlib.Path(directory)
        gh = tmp / "gh"
        gh.write_text(fake_gh)
        gh.chmod(0o755)
        calls = tmp / "calls"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
        env.update(PATH=str(tmp) + os.pathsep + os.environ["PATH"], KIT_REPO="owner/repo",
                   KIT_WORK=str(tmp / "work"), CALLS=str(calls), RULE_ERROR=error,
                   XDG_STATE_HOME=str(tmp / "state"))  # this case's own rate-limit guard (#353), never the host's
        result = subprocess.run([sys.executable, "-B", str(root / "agent-kit/land/land_pr.py"),
                                 "1", head, "reviewer", head, "review"],
                                env=env, capture_output=True, text=True, check=False)
        return result, [json.loads(line) for line in calls.read_text().splitlines()]


result, calls = land("gh: " + plan_message + " (HTTP 403)")
assert "STOP: required checks not green" in result.stderr and "classic-ci" in result.stderr, result.stderr
assert any("/protection/required_status_checks" in arg for call in calls for arg in call), calls

for error in ("gh: Bad credentials (HTTP 401)", "gh: Not Found (HTTP 404)",
              "gh: server error (HTTP 500)", "network unreachable",
              "gh: Resource not accessible (HTTP 403)",
              "gh: " + plan_message + " (HTTP 500)", ""):
    result, calls = land(error)
    assert result.returncode != 0 and "STOP: gh api repos/owner/repo/rules/branches/main failed:" in result.stderr, error
    assert not any("/protection/required_status_checks" in arg for call in calls for arg in call), error

# A rate limit is not a failed rules read: land stops as LIMITED (exit 75) and the loop waits out the block (#353).
result, calls = land("gh: API rate limit exceeded (HTTP 403)")
assert result.returncode == 75 and "RESULT: LIMITED until=" in result.stdout, (result.returncode, result.stdout[-300:],
                                                                              result.stderr[-300:])
assert not any("/protection/required_status_checks" in arg for call in calls for arg in call), calls

print("issue 303 rules plan gate: passed")
