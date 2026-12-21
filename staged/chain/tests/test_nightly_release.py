"""Nightly release planning: version, window and notes, on a throwaway git repo. Stub-only: no network, no gh."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile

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
