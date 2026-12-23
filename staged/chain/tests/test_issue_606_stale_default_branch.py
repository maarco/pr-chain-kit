"""A stale clone's origin/HEAD must not override GitHub's current default branch (#606)."""

import json
import pathlib
import subprocess
import tempfile

import test_init_flags as fixture


def main():
    with tempfile.TemporaryDirectory(prefix="stale-default-") as raw:
        env, repo, _ = fixture.setup(pathlib.Path(raw))
        subprocess.run(["git", "-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD",
                        "refs/remotes/origin/old-default"], check=True, env=env)
        gh = pathlib.Path(env["PATH"].split(":", 1)[0]) / "gh"
        gh.write_text(gh.read_text().replace('  "api user --jq .login") echo alice ;;',
                      '  "api repos/owner/project --jq .default_branch") echo current-default ;;\n'
                      '  "api user --jq .login") echo alice ;;'))
        result = fixture.init(env, repo, "--detect")
        assert result.returncode == 0, result.stdout + result.stderr
        detected = json.loads(result.stdout)
        assert detected["default_branch"] == "current-default", detected
    print("init prefers GitHub's current default branch: ok")


if __name__ == "__main__":
    main()
