"""Nightly release planning: version, window and notes, on a throwaway git repo. Stub-only: no network, no gh."""
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("nightly_release", ROOT / "chain/nightly_release.py")
nr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nr)

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

workflow = (ROOT / ".github/workflows/nightly.yml").read_text()
scheduled_times = re.findall(r'^\s+- cron: "([^"]+)"', workflow, re.MULTILINE)
check("workflow uses staggered off-hour starts", scheduled_times, ["23 7 * * *", "23 8 * * *", "23 9 * * *"])
missing_release_lookup = next(
    line.strip() for line in workflow.splitlines() if "release_published_at=$(gh release " in line
)
missing_release_probe = subprocess.run(
    [
        "bash",
        "-e",
        "-c",
        'gh() { return 0; }; release_tag=v1.2.3; '
        + missing_release_lookup
        + '; test -z "$release_published_at"',
    ],
    capture_output=True,
    text=True,
    check=False,
)
check("missing Release metadata does not abort scheduled planning", missing_release_probe.returncode, 0)
lookup_error_probe = subprocess.run(
    [
        "bash",
        "-e",
        "-c",
        'gh() { return 1; }; release_tag=v1.2.3; ' + missing_release_lookup,
    ],
    capture_output=True,
    text=True,
    check=False,
)
check("Release lookup errors remain visible", lookup_error_probe.returncode, 1)

R = pathlib.Path(tempfile.mkdtemp(prefix="nightly--"))
env = os.environ | {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
def sh(*a):
    return subprocess.run(a, cwd=R, check=True, capture_output=True, text=True, env=env).stdout.strip()
def commit(msg, **files):
    for name, text in files.items():
        p = R / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sh("git", "add", "-A")
    sh("git", "commit", "-qm", msg)

def repo_with_release_aged(hours, annotated_tag=False):
    root = pathlib.Path(tempfile.mkdtemp(prefix="nightly-age--"))

    def run(*args, command_env=env):
        return subprocess.run(args, cwd=root, check=True, capture_output=True, text=True, env=command_env).stdout.strip()

    def make_commit(msg, files, command_env=env):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        run("git", "add", "-A", command_env=command_env)
        run("git", "commit", "-qm", msg, command_env=command_env)

    released_at = int(time.time()) - hours * 60 * 60
    release_env = env | {
        "GIT_AUTHOR_DATE": f"@{released_at} +0000",
        "GIT_COMMITTER_DATE": f"@{released_at} +0000",
    }
    run("git", "init", "-q", "-b", "main")
    make_commit("release", {
        "pr_chain_kit/__init__.py": '__version__ = "0.1.0"\n',
        "chain/migrations.json": '{"releases": []}\n',
    }, release_env)
    if annotated_tag:
        run("git", "tag", "-a", "v0.1.0", "-m", "release")
    else:
        run("git", "tag", "v0.1.0")
    make_commit("change after release", {"README.md": "new change\n"})
    return root


recent_release = repo_with_release_aged(11)
older_release = repo_with_release_aged(13)
recent_annotated_tag = repo_with_release_aged(20, annotated_tag=True)
recent_lightweight_tag = repo_with_release_aged(20)
previous_release_time = os.environ.get("PR_CHAIN_RELEASE_PUBLISHED_AT")
previous_event_name = os.environ.get("GITHUB_EVENT_NAME")
try:
    os.environ["GITHUB_EVENT_NAME"] = "schedule"
    os.environ["PR_CHAIN_RELEASE_PUBLISHED_AT"] = str(int(time.time()) - 60 * 60)
    check("scheduled run skips with a recent annotated tag on an older commit",
          nr.plan(recent_annotated_tag)["skip"], True)
    check("scheduled run skips with a recent lightweight tag on an older commit",
          nr.plan(recent_lightweight_tag)["skip"], True)
    os.environ["PR_CHAIN_RELEASE_PUBLISHED_AT"] = str(int(time.time()) - 11 * 60 * 60)
    check("scheduled run skips with a release 11 hours old", nr.plan(recent_release)["skip"], True)
    os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
    check("manual run proceeds with a release 11 hours old", nr.plan(recent_release)["skip"], False)
    os.environ["GITHUB_EVENT_NAME"] = "schedule"
    os.environ["PR_CHAIN_RELEASE_PUBLISHED_AT"] = str(int(time.time()) - 13 * 60 * 60)
    check("scheduled run proceeds with a release 13 hours old", nr.plan(older_release)["skip"], False)
finally:
    if previous_release_time is None:
        os.environ.pop("PR_CHAIN_RELEASE_PUBLISHED_AT", None)
    else:
        os.environ["PR_CHAIN_RELEASE_PUBLISHED_AT"] = previous_release_time
    if previous_event_name is None:
        os.environ.pop("GITHUB_EVENT_NAME", None)
    else:
        os.environ["GITHUB_EVENT_NAME"] = previous_event_name
# The remaining cases exercise ordinary release planning, independent of the workflow that runs this test.
os.environ["GITHUB_EVENT_NAME"] = "push"
sh("git", "init", "-q", "-b", "main")
commit("start", **{"pr_chain_kit/__init__.py": '__version__ = "0.1.0"\n', "chain/migrations.json": '{"releases": []}\n',
                   "changes/1.fixed.md": "- old fix before 0.1.0 (#1).\n"})
sh("git", "tag", "v0.1.0")

check("nothing since the tag: skip", (nr.plan(R)["skip"], nr.plan(R)["why"]), (True, "nothing merged since v0.1.0"))

commit("fix a", **{"changes/2.fixed.md": "- fixed a (#2).\n"})
commit("add b", **{"changes/3.added.md": "- added b (#3).\n", "changes/9.safety.md": "safer c, filed without a dash (#9).\n"})
p = nr.plan(R)
check("a merge since the tag: patch bump", (p["skip"], p["tag"], p["previous"]), (False, "v0.1.1", "v0.1.0"))
check("notes hold only fragments added in the window, grouped by kind",
      p["notes"], "### Added\n- added b (#3).\n\n### Fixed\n- fixed a (#2).\n\n### Safety\n- safer c, filed without a dash (#9).\n")

# The workflow's steps: prepare, commit on top of main, tag that commit, leave main alone.
main_head = sh("git", "rev-parse", "HEAD")
p = nr.prepare(R)
check("prepare writes the version", (R / "pr_chain_kit/__init__.py").read_text(), '__version__ = "0.1.1"\n')
check("prepare writes notes naming the previous release", (R / "notes.md").read_text().startswith("Nightly release v0.1.1 ("), True)
(R / "notes.md").unlink()
sh("git", "commit", "-qam", "chore(release): v0.1.1", "-m", "Pr-Chain-Release: nightly")
sh("git", "tag", "v0.1.1")
sh("git", "checkout", "-q", main_head)
sh("git", "checkout", "-q", "-B", "main")
check("main keeps its own version line", (R / "pr_chain_kit/__init__.py").read_text(), '__version__ = "0.1.0"\n')
check("right after a release: skip", nr.plan(R)["skip"], True)

commit("fix d", **{"changes/4.fixed.md": "- fixed d (#4).\n"})
p = nr.plan(R)
check("the next window starts at the commit the release was cut from", (p["tag"], p["notes"]), ("v0.1.2", "### Fixed\n- fixed d (#4).\n"))

commit("plan 0.2.0", **{"chain/migrations.json": json.dumps({"releases": [{"version": "0.2.0", "breaking": False}]})})
check("a newer release declared in migrations.json wins over the patch step", nr.plan(R)["tag"], "v0.2.0")
commit("old entry", **{"chain/migrations.json": json.dumps({"releases": [{"version": "0.1.0"}, "junk"]})})
check("an older or malformed declared release is ignored", nr.plan(R)["tag"], "v0.1.2")

commit("no notes", README="x\n")
sh("git", "tag", "v0.1.2")
commit("code only", README="y\n")
check("a window with no fragments still releases, saying so", nr.plan(R)["notes"], "No release notes were filed for this window.\n")

print("\nFAILED: " + ", ".join(fails) if fails else "\nall nightly-release checks passed")
sys.exit(1 if fails else 0)
