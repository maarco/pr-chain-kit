"""#331: no workflow step writes global git config. Run by hand on a real machine to reproduce CI, a
`git config --global user.name ci` step replaced that machine's own identity, and its commits went out as `ci`.
The tests job gets the git identity and default branch from job-scoped environment variables instead."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
workflows = sorted(ROOT.glob(".github/workflows/*.yml")) + sorted(ROOT.glob("starter-pack/.github/workflows/*.yml"))
assert workflows, "no workflows found"
for wf in workflows:
    for n, line in enumerate(wf.read_text().splitlines(), 1):
        assert not re.search(r"git\s+config\s+--global", line), f"{wf.relative_to(ROOT)}:{n} writes global git config: {line.strip()}"

ci = (ROOT / ".github/workflows/ci.yml").read_text()
tests_job = re.search(r"(?ms)^  tests:\n(.*?)(?=^  [A-Za-z0-9_-]+:\s*$|\Z)", ci)
assert tests_job, "ci.yml has no tests job"
checkout = re.search(r"(?ms)^      - uses: actions/checkout@v4\n(.*?)(?=^      - |^      #|\Z)", tests_job.group(1))
assert checkout, "tests job has no checkout step"
assert re.search(r"(?m)^          set-safe-directory: \$\{\{ runner\.environment == 'github-hosted' \}\}(?:\s+#.*)?$",
                 checkout.group(1)), (
    "the tests checkout must skip its global safe.directory write on the shared macOS runner"
)
env = re.search(r"(?m)^    env:\n((?:^      .*\n)+)", tests_job.group(1))
assert env, "ci.yml does not set environment variables for the tests job"
expected = {
    "GIT_AUTHOR_NAME": "ci",
    "GIT_AUTHOR_EMAIL": "ci@example.invalid",
    "GIT_COMMITTER_NAME": "ci",
    "GIT_COMMITTER_EMAIL": "ci@example.invalid",
    "GIT_CONFIG_COUNT": '"1"',
    "GIT_CONFIG_KEY_0": "init.defaultBranch",
    "GIT_CONFIG_VALUE_0": "main",
}
for name, value in expected.items():
    assert re.search(rf"^      {name}:\s*{re.escape(value)}\s*$", env.group(1), re.MULTILINE), (
        f"ci.yml tests job must set {name} to {value}"
    )
print("PASS")
