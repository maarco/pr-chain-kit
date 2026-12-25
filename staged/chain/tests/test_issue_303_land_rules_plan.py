"""Landing tolerates exact plan-gated policy reads while preserving effective and configured checks."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
no_wait = """import runpy, sys
sys.path.insert(0, sys.argv[1]); import fixture_config; fixture_config.no_line()  # a limit is answered at once (#731)
sys.argv = sys.argv[2:]; sys.path.insert(0, __import__("os").path.dirname(sys.argv[0])); runpy.run_path(sys.argv[0], run_name="__main__")
"""
head = "a" * 40
plan_message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
plan_error = "gh: " + plan_message + " (HTTP 403)"
fake_gh = f'''#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
with open(os.path.join(os.environ["FAKE_GH"], "calls"), "a") as calls:
    calls.write(json.dumps(args) + "\\n")
world = json.load(open(os.path.join(os.environ["FAKE_GH"], "world.json")))
if args[:3] == ["auth", "token", "--user"]:
    print("token")
elif args[:2] == ["pr", "view"]:
    print(json.dumps(world["pr"]))
elif args[0] == "api" and "/rules/branches/" in args[1]:
    if world["rules_error"]:
        print(json.dumps({{"message": world["rules_error"]}}))
        print(world["rules_error"], file=sys.stderr)
        sys.exit(1)
    print(json.dumps(world["rules"]))
elif args[0] == "api" and "/protection/required_status_checks" in args[1]:
    if world["classic_error"]:
        print(json.dumps({{"message": world["classic_error"]}}))
        print(world["classic_error"], file=sys.stderr)
        sys.exit(1)
    print(json.dumps(world["classic"]))
elif args[0] == "api" and "POST" in args and any(x.endswith("/statuses/" + "{head}") for x in args):
    print("{{}}")
elif args[0] == "api" and any(x.endswith("/reviews") for x in args):
    print("")
elif args[:2] == ["pr", "review"]:
    pass
elif args[:2] == ["pr", "ready"]:
    pass
else:
    print("unexpected gh call", file=sys.stderr)
    sys.exit(1)
'''


def land(*, rules_error=None, classic_error=None, rules=None, classic=None, rollup=None,
         checks=("ci/tests",), reported_head=head, approve_only=False):
    with tempfile.TemporaryDirectory(prefix="issue-303-") as directory:
        tmp = pathlib.Path(directory)
        gh = tmp / "gh"
        gh.write_text(fake_gh)
        gh.chmod(0o755)
        pr = {"state": "OPEN", "isDraft": False, "headRefOid": reported_head, "author": {"login": "author"},
              "baseRefName": "main", "baseRefOid": "b" * 40, "mergeStateStatus": "CLEAN",
              "reviewDecision": "APPROVED", "mergedBy": None, "mergeCommit": None,
              "statusCheckRollup": rollup if rollup is not None else []}
        (tmp / "world.json").write_text(json.dumps({
            "pr": pr, "rules_error": rules_error, "classic_error": classic_error,
            "rules": rules if rules is not None else [],
            "classic": classic if classic is not None else {"contexts": [], "checks": []},
        }))
        calls_file = tmp / "calls"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
        configured = checks if isinstance(checks, str) else ",".join(checks)
        env.update(PATH=str(tmp) + os.pathsep + os.environ["PATH"], FAKE_GH=str(tmp), KIT_REPO="owner/repo",
                   KIT_WORK=str(tmp / "work"), KIT_MERGER="bot", KIT_CHECKS=configured,
                   XDG_STATE_HOME=str(tmp / "state"))  # isolated rate-limit guard (#353), never the host's
        args = [sys.executable, "-B", "-c", no_wait, str(root / "chain/tests"), str(root / "agent-kit/land/land_pr.py"),
                "1", head, "reviewer", head, "review"]
        if approve_only:
            args.append("--approve-only")
        result = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
        calls = [json.loads(line) for line in calls_file.read_text().splitlines()]
        return result, calls


def endpoint_calls(calls, needle):
    return [call for call in calls if call[:1] == ["api"] and any(needle in arg for arg in call)]


def no_write_calls(calls):
    return not any(call[:2] == ["pr", "review"] or "POST" in call for call in calls)


# A rules API plan response is tolerated only while classic protection remains readable and enforces its contexts.
result, calls = land(rules_error=plan_error,
                     classic={"contexts": ["classic-ci"], "checks": []},
                     rollup=[{"name": "classic-ci", "conclusion": "FAILURE"}])
assert "STOP: required checks not green" in result.stderr and "classic-ci" in result.stderr, result.stderr
assert endpoint_calls(calls, "/protection/required_status_checks"), calls
assert no_write_calls(calls), calls

# The inverse combination uses the ruleset's effective check names, including when classic protection is plan-gated.
result, calls = land(classic_error=plan_error,
                     rules=[{"type": "required_status_checks", "parameters": {
                         "required_status_checks": [{"context": "rules-ci"}]}}],
                     rollup=[{"name": "rules-ci", "conclusion": "FAILURE"}])
assert "STOP: required checks not green" in result.stderr and "rules-ci" in result.stderr, result.stderr
assert endpoint_calls(calls, "/rules/branches/") and endpoint_calls(calls, "/protection/required_status_checks"), calls
assert no_write_calls(calls), calls

# When both policy sources are plan-gated, configured blocking checks are the only local gate: missing and red fail
# before any status or approval write, while a successful configured context on the pinned head permits approve-only.
for label, rollup in (("missing", []),
                      ("red", [{"name": "ci/tests", "conclusion": "FAILURE"}])):
    result, calls = land(rules_error=plan_error, classic_error=plan_error, rollup=rollup)
    assert result.returncode != 0 and "STOP: required checks not green" in result.stderr, (label, result.stderr)
    assert "ci/tests" in result.stderr and no_write_calls(calls), (label, result.stderr, calls)

result, calls = land(rules_error=plan_error, classic_error=plan_error,
                     rollup=[{"name": "ci/tests", "conclusion": "SUCCESS"},
                             {"name": "optional-smoke", "conclusion": "FAILURE"}], approve_only=True)
assert result.returncode == 0, (result.stdout, result.stderr)
assert endpoint_calls(calls, "/rules/branches/") and endpoint_calls(calls, "/protection/required_status_checks"), calls
assert any(call[:2] == ["api", "-X"] and "POST" in call for call in calls), calls

result, calls = land(rules_error=plan_error, classic_error=plan_error, checks="json:[]")
assert result.returncode != 0 and "no checks are configured" in result.stderr, result.stderr
assert no_write_calls(calls), calls

# An unreadable policy source, including an ordinary permission 403, still stops before the other source is used.
for error in ("gh: Bad credentials (HTTP 401)", "gh: Resource not accessible by integration (HTTP 403)",
              "gh: Not Found (HTTP 404)", "gh: server error (HTTP 500)", "network unreachable",
              "gh: " + plan_message + " (HTTP 500)", "prefix " + plan_error):
    result, calls = land(rules_error=error, classic={"contexts": ["classic-ci"], "checks": []},
                         rollup=[{"name": "classic-ci", "conclusion": "SUCCESS"}])
    assert result.returncode != 0 and "STOP: gh api repos/owner/repo/rules/branches/main failed:" in result.stderr, error
    assert not endpoint_calls(calls, "/protection/required_status_checks") and no_write_calls(calls), (error, calls)

# A typical classic permission 403 is not mistaken for plan unavailability when rules read succeeds.
result, calls = land(classic_error="gh: Resource not accessible by integration (HTTP 403)",
                     rules=[{"type": "required_status_checks", "parameters": {
                         "required_status_checks": [{"context": "rules-ci"}]}}],
                     rollup=[{"name": "rules-ci", "conclusion": "SUCCESS"}])
assert result.returncode != 0 and "STOP: classic required checks" in result.stderr, result.stderr
assert no_write_calls(calls), calls

# Do not accept plan-like text unless both the exact response and HTTP 403 match; malformed successful payloads also stop.
result, calls = land(rules_error=plan_error, classic_error="gh: Resource not accessible by integration (HTTP 403)")
assert result.returncode != 0 and "STOP: classic required checks" in result.stderr, result.stderr
assert no_write_calls(calls), calls
for rules, classic, expected in (({"unexpected": "object"}, None, "invalid rules response"),
                                ([], [], "classic required checks")):
    result, calls = land(rules=rules, classic=classic, rollup=[])
    assert result.returncode != 0 and expected in result.stderr, (result.stderr, expected)
    assert no_write_calls(calls), calls
for rules in ([None],
              [{"type": "required_status_checks", "parameters": {"required_status_checks": [None]}}],
              [{"type": "required_status_checks", "parameters": {"required_status_checks": [{}]}}],
              [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": 7}]}}],
              [{"type": "required_status_checks", "parameters": {}}]):
    result, calls = land(rules=rules, rollup=[])
    assert result.returncode != 0 and "invalid rules response" in result.stderr, (rules, result.stderr)
    assert not endpoint_calls(calls, "/protection/required_status_checks") and no_write_calls(calls), (rules, calls)

# The configured fallback is bound to the reviewed head; a stale PR head is refused before policy reads or writes.
result, calls = land(rules_error=plan_error, classic_error=plan_error,
                     rollup=[{"name": "ci/tests", "conclusion": "SUCCESS"}], reported_head="c" * 40)
assert result.returncode != 0 and "expected OPEN at" in result.stderr, result.stderr
assert not endpoint_calls(calls, "/rules/branches/") and no_write_calls(calls), calls

# A rate limit still exits through the shared LIMITED protocol instead of becoming a plan-unavailable response.
result, calls = land(rules_error="gh: API rate limit exceeded (HTTP 403)",
                     classic={"contexts": [], "checks": []})
assert result.returncode == 75 and "RESULT: LIMITED until=" in result.stdout, (result.returncode, result.stdout,
                                                                             result.stderr)
assert not endpoint_calls(calls, "/protection/required_status_checks"), calls

print("issue 303 rules and classic plan gate: passed")
