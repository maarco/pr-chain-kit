"""`pr-chain init` takes its answers as options and detects the rest, so an agent can run setup (#606)."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]

GH = """#!/bin/sh
case "$*" in
  "auth status"|"auth status --no-refresh") printf 'Logged in to github.com account alice (keyring)\\nLogged in to github.com account review-bot (keyring)\\n' ;;
  "auth token --no-refresh"|"auth token --no-refresh --user alice"|"auth token --no-refresh --user review-bot") echo token ;;
  "auth token"*) exit 1 ;;
  "api user --jq .login") echo alice ;;
  "api repos/owner/project/rules/branches/trunk") cat "$RULES" ;;
  "api repos/owner/project/branches/trunk/protection/required_status_checks") cat "$PROTECTION" ;;
  "api repos/owner/project/commits/trunk/check-runs"*) echo build; echo lint ;;
esac
"""
RULES = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci/tests"}]}}]


def setup(tmp, rules=RULES, protection=None):
    home, tools, repo = tmp / "home", tmp / "tools", tmp / "project"
    home.mkdir()
    tools.mkdir()
    real_git = shutil.which("git")
    (tools / "git").symlink_to(real_git)
    for name, body in (("gh", GH), ("codex", "#!/bin/sh\n")):
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    (tmp / "rules.json").write_text(json.dumps(rules))
    (tmp / "protection.json").write_text(json.dumps(protection or {}))
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PYTHONPATH=str(ROOT),
               XDG_STATE_HOME=str(home / "state"),
               PATH=f"{tools}:/bin:/usr/bin",
               RULES=str(tmp / "rules.json"), PROTECTION=str(tmp / "protection.json"),
               GIT_CONFIG_GLOBAL="/dev/null")
    for args in (("init", "-q", "-b", "work", str(repo)), ("-C", str(repo), "remote", "add", "origin", "git@github.com:owner/project.git"),
                 ("-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")):
        subprocess.run([real_git, *args], check=True, env=env)
    return env, repo, home / ".config" / "pr-chain" / "config"


def init(env, repo, *args, answers=""):
    return subprocess.run([sys.executable, "-B", "-m", "pr_chain_kit.cli", "init", *args], cwd=repo, env=env,
                          input=answers, text=True, capture_output=True, check=False, timeout=60)


def main():
    with tempfile.TemporaryDirectory(prefix="init-flags-") as raw:
        base = pathlib.Path(raw).resolve()

        (base / "a").mkdir()
        env, repo, config = setup(base / "a")
        r = init(env, repo, "--detect")
        assert r.returncode == 0, r.stderr
        seen = json.loads(r.stdout)
        assert seen["repo"] == "owner/project" and seen["checkout"] == str(repo), seen
        assert seen["default_branch"] == "trunk" and seen["author"] == "alice", seen
        assert seen["other_accounts"] == ["review-bot"] and seen["checks"] == ["ci/tests"], seen
        state = pathlib.Path(env["XDG_STATE_HOME"])
        assert not state.exists(), f"--detect wrote state: {list(state.rglob('*')) if state.exists() else []}"
        assert not config.exists(), "--detect wrote files"

        r = init(env, repo, "--yes")
        assert r.returncode != 0 and "--approver" in r.stdout + r.stderr and "review-bot" in r.stdout + r.stderr, r
        assert "GitHub repo (owner/name)" not in r.stdout and not config.exists(), r.stdout

        r = init(env, repo, "--yes", "--approver", "alice")
        assert r.returncode != 0 and not config.exists(), "the author cannot approve their own PRs"

        r = init(env, repo, "--yes", "--approver", "nobody")
        assert r.returncode != 0 and "nobody" in r.stdout and not config.exists(), r.stdout

        r = init(env, repo, "--dry-run", "--yes", "--approver", "review-bot")
        assert r.returncode == 0 and not config.exists(), r.stdout + r.stderr

        r = init(env, repo, "--yes", "--approver", "review-bot", "--landing", "batch", "--ui", "off")
        assert r.returncode == 0, r.stdout + r.stderr
        settings = json.loads((config / "settings.json").read_text())
        assert settings["repo"]["slug"] == "owner/project" and settings["repo"]["checkout"] == str(repo), settings["repo"]
        assert settings["repo"]["default_branch"] == "trunk", settings["repo"]
        assert settings["accounts"]["merger"] == "review-bot" and settings["accounts"]["checks"] == ["ci/tests"]
        assert settings["land"]["mode"] == "batch" and settings["ui"]["enabled"] is False, settings
        check = subprocess.run([sys.executable, "-B", "-m", "pr_chain_kit.cli", "validate-config", str(config / "config.json")],
                               env=env, cwd=repo, text=True, capture_output=True, check=False)
        assert check.returncode == 0, check.stdout + check.stderr

        # no required checks on the branch: --yes must not guess one, it names what it saw
        (base / "b").mkdir()
        env, repo, config = setup(base / "b", rules=[])
        r = init(env, repo, "--yes", "--approver", "review-bot")
        assert r.returncode != 0 and "--checks" in r.stdout and "build" in r.stdout and not config.exists(), r.stdout

        # whitespace is not an explicit answer to the required checks question
        (base / "blank-checks").mkdir()
        env, repo, config = setup(base / "blank-checks", rules=[])
        r = init(env, repo, "--yes", "--approver", "review-bot", "--checks", " ")
        assert r.returncode != 0 and "--checks" in r.stdout and not config.exists(), r.stdout

        # classic branch protection keeps required checks outside the rulesets endpoint
        (base / "classic").mkdir()
        env, repo, config = setup(base / "classic", rules=[], protection={"contexts": ["legacy/required"], "checks": []})
        r = init(env, repo, "--detect")
        assert r.returncode == 0, r.stderr
        seen = json.loads(r.stdout)
        assert seen["checks"] == ["legacy/required"], seen

        # neither the clone nor GitHub can supply a default branch: --yes must ask for it explicitly
        (base / "d").mkdir()
        env, repo, config = setup(base / "d")
        subprocess.run(["git", "-C", str(repo), "symbolic-ref", "--delete", "refs/remotes/origin/HEAD"],
                       check=True, env=env)
        r = init(env, repo, "--yes", "--approver", "review-bot", "--checks", "ci/tests")
        assert r.returncode != 0 and "--default-branch" in r.stdout + r.stderr and not config.exists(), r.stdout + r.stderr

        # the questions still work, with detected values as their defaults
        (base / "c").mkdir()
        env, repo, config = setup(base / "c")
        r = init(env, repo, answers="\n\n\n\n\n")
        assert r.returncode == 0, r.stdout + r.stderr
        settings = json.loads((config / "settings.json").read_text())
        assert settings["repo"]["slug"] == "owner/project" and settings["accounts"]["trusted"] == ["alice"], settings
        assert settings["accounts"]["merger"] == "review-bot", settings["accounts"]

        (base / "e").mkdir()
        env, repo, config = setup(base / "e")
        checkout = base / "e" / "🚀 checkout"
        checkout.mkdir()
        r = init(env, repo, "--yes", "--repo", "owner/project", "--checkout", str(checkout),
                 "--default-branch", "trunk", "--author", "alice", "--approver", "review-bot",
                 "--checks", "ci/tests")
        assert r.returncode == 0, r.stdout + r.stderr
        settings = json.loads((config / "settings.json").read_text())
        assert settings["repo"]["checkout"] == str(checkout), settings["repo"]

        (base / "dashed-branch").mkdir()
        env, repo, config = setup(base / "dashed-branch")
        r = init(env, repo, "--yes", "--repo", "owner/project", "--checkout", str(repo),
                 "--default-branch=--foo", "--author", "alice", "--approver", "review-bot", "--checks", "ci/tests")
        assert r.returncode == 0, r.stdout + r.stderr
        settings = json.loads((config / "settings.json").read_text())
        assert settings["repo"]["default_branch"] == "--foo", settings["repo"]

        (base / "f").mkdir()
        env, repo, config = setup(base / "f")
        r = init(env, repo, "--yes", "--approver", "review-bot", "--checks", ' ["ci/tests", "lint"]')
        assert r.returncode == 0, r.stdout + r.stderr
        settings = json.loads((config / "settings.json").read_text())
        assert settings["accounts"]["checks"] == ["ci/tests", "lint"], settings["accounts"]["checks"]
    print("init flags: detect, --yes, refusals and detected defaults: ok")


if __name__ == "__main__":
    main()
