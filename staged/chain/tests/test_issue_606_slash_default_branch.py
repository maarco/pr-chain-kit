"""Init detects check data for default branch names containing slashes (#606)."""

import json
import pathlib
import tempfile

import test_init_flags as fixture


def main():
    cases = (
        (fixture.RULES, {}, ["ci/tests"], []),
        ([], {"contexts": ["legacy/required"], "checks": []}, ["legacy/required"], []),
        ([], {}, [], ["build", "lint"]),
    )
    with tempfile.TemporaryDirectory(prefix="slash-default-branch-") as raw:
        root = pathlib.Path(raw)
        for index, (rules, protection, checks, seen_checks) in enumerate(cases):
            folder = root / str(index)
            folder.mkdir()
            env, repo, _ = fixture.setup(folder, rules=rules, protection=protection)
            gh = pathlib.Path(env["PATH"].split(":", 1)[0]) / "gh"
            script = fixture.GH.replace(
                '  "api user --jq .login") echo alice ;;',
                '  "api repos/owner/project --jq .default_branch") echo release/next ;;\n'
                '  "api user --jq .login") echo alice ;;',
            )
            script = script.replace("rules/branches/trunk", "rules/branches/release%2Fnext")
            script = script.replace("branches/trunk/protection", "branches/release%2Fnext/protection")
            script = script.replace("commits/trunk/check-runs", "commits/release%2Fnext/check-runs")
            gh.write_text(script)

            result = fixture.init(env, repo, "--detect")
            assert result.returncode == 0, result.stdout + result.stderr
            detected = json.loads(result.stdout)
            assert detected["default_branch"] == "release/next", detected
            assert detected["checks"] == checks, detected
            assert detected["seen_checks"] == seen_checks, detected
    print("slash default branch required and observed checks: ok")


if __name__ == "__main__":
    main()
