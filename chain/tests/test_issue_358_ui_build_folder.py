#!/usr/bin/env python3
"""A UI reviewer may build the pull request's frontend, and its sandbox still protects every source file (#358)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import fixture_config
import test_shared_worker_entry as entry

git = entry.git
# What an agent does in its folder. It writes one line for each step, so a refused write is visible and not fatal.
AGENT = """
import os, pathlib
web, report = pathlib.Path({web!r}), pathlib.Path({report!r})
def step(name, path):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x')
        return name + ' written'
    except OSError as exc:
        return name + ' refused'
def through(name, make):
    link = web / 'dist' / name
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        make(link)
    except OSError as exc:
        return name + ' not made'
    return step(name, link)
report.write_text('PASS\\n' + '\\n'.join([
    step('build', web / 'dist/assets/index.js'), step('source', web / 'src/app.tsx'),
    step('new source', web / 'src/new.tsx'), step('other', web.parent / 'other/dist/index.js'),
    'npm changes nothing: ' + os.environ.get('npm_config_dry_run', 'no'),
    step('vite temp', web / 'node_modules/.vite-temp/vite.config.ts'),
    step('vite cache', web / 'node_modules/.vite/deps/_metadata.json'),
    through('symlink', lambda link: link.symlink_to('../src/app.tsx')),
    through('hard link', lambda link: os.link(web / 'src/app.tsx', link))]))
"""

VITE_AGENT = """
import pathlib, subprocess
web, report = pathlib.Path({web!r}), pathlib.Path({report!r})
result = subprocess.run(["node", str(web / "node_modules/vite/bin/vite.js"), "build"],
                        cwd=web, capture_output=True, text=True)
page = web / "dist/index.html"
rendered = result.returncode == 0 and page.is_file() and 'id="app"' in page.read_text()
report.write_text("PASS\\n" + ("vite rendered page" if rendered else "vite failed\\n" + result.stderr))
"""


@unittest.skipUnless(shutil.which("bwrap") or shutil.which("sandbox-exec"),
                     "needs the platform's normal read-only wrapper")
class BuildFolder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        entry.SharedWorkerEntryTest.setUpClass()
        cls.pc = entry.SharedWorkerEntryTest.pc

    def setUp(self):
        self.helper = entry.SharedWorkerEntryTest("test_host_review_can_write_output_but_not_source")
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        self.work, self.outdir = self.helper.workspace, self.helper.outdir
        for name in ("web/src/app.tsx", "other/index.js"):
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text("source\n")
        (self.work / ".gitignore").write_text("dist/\n")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-qm", "frontend")

    def stage(self, role, build_dirs=("web/dist",), frontend_dir="", agent=AGENT):
        """Run a stage with its real sandbox and give back what its agent could write."""
        report = self.outdir / ("ui-verdict.md" if role == "ui" else "verdict.md")
        script = agent.format(web=str(self.work.resolve() / "web"), report=str(report))
        pc = self.pc
        with self.helper._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable), \
             patch.object(pc, "CHECKOUT", self.work), patch.object(pc, "WT_ROOT", self.work.parent), \
             patch.object(pc, "wt_for", return_value=self.work):
            pc.CFG.ui_build_dirs = build_dirs
            pc.CFG.ui_frontend_dir = frontend_dir
            result = pc._run_shared_agent(
                role, "fixture:model", self.outdir / "brief.md", self.outdir if role == "ui" else self.work, self.outdir,
                7, None, None, dict(os.environ), "fixture prompt")
        self.assertEqual(result["rc"], 0, (result, (self.outdir / "err.txt").read_text()))
        self.last_result = result
        return report.read_text().splitlines()[1:]

    def test_a_ui_reviewer_builds_and_cannot_touch_source(self):
        self.assertEqual(self.stage("ui")[:4], ["build written", "source refused", "new source refused", "other refused"])
        self.assertFalse((self.work / "web/dist").exists(), "the build came back into the pull request's folder")
        self.assertEqual(git(self.work, "status", "--porcelain"), "")

    def test_a_ui_worker_reports_only_the_folders_it_opened(self):
        self.stage("ui")
        paths = self.last_result.get("_ui_writable_paths", ())
        self.assertIn("web/dist", paths)
        self.assertNotIn("web/src", paths)

    def test_a_refused_source_link_is_checked_before_the_worker_copy_is_removed(self):
        agent = """
import pathlib
web, report = pathlib.Path({web!r}), pathlib.Path({report!r})
target = web / 'dist' / 'escape'
target.parent.mkdir(parents=True, exist_ok=True)
target.symlink_to('../src/app.tsx')
report.write_text("FAIL\\nhead h0\\nFindings:\\n- P2 none: THE shot - cannot be produced "
                  "(EROFS: read-only file system, open '" + str(target) + "') - proof failed\\n")
"""
        self.stage("ui", agent=agent)
        self.assertIn("_ui_sandbox_blocked", self.last_result)
        self.assertFalse(self.last_result["_ui_sandbox_blocked"])

    def test_a_link_in_the_build_folder_cannot_change_source(self):
        # The sandbox checks the file that a link leads to, not the folder that holds the link.
        symlink, hard_link = self.stage("ui")[7:]
        self.assertEqual(symlink, "symlink refused")
        self.assertIn(hard_link, ("hard link refused", "hard link not made"))
        self.assertEqual((self.work / "web/src/app.tsx").read_text(), "source\n")

    def test_a_ui_reviewer_can_write_vite_caches_in_private_dependencies(self):
        packages = self.helper.root / "installed-packages"
        (packages / "kept").mkdir(parents=True)
        (packages / "kept/index.js").write_text("module.exports = 1\n")
        (self.work / ".git/info/exclude").write_text("/web/node_modules\n")
        (self.work / "web/node_modules").symlink_to(packages, target_is_directory=True)
        with patch.object(self.pc, "WORK", self.helper.root):
            results = self.stage("ui", build_dirs=("web/dist",), frontend_dir="web")
        self.assertEqual(results[5:7], ["vite temp written", "vite cache written"])
        self.assertFalse((packages / ".vite-temp/vite.config.ts").exists())
        self.assertFalse((packages / ".vite/deps/_metadata.json").exists())
        self.assertEqual(git(self.work, "status", "--porcelain"), "")

    def test_real_vite_build_runs_in_the_sandbox_and_renders_a_page(self):
        npm = shutil.which("npm")
        self.assertIsNotNone(npm, "the UI sandbox regression needs npm")
        web = self.work / "web"
        web.mkdir(exist_ok=True)
        (web / "index.html").write_text('<div id="app"></div><script type="module" src="/src/main.js"></script>\n')
        (web / "vite.config.mjs").write_text('import { defineConfig } from "vite"; export default defineConfig({});\n')
        (web / "src/main.js").parent.mkdir(parents=True, exist_ok=True)
        (web / "src/main.js").write_text('document.querySelector("#app").textContent = "rendered";\n')
        (self.work / ".git/info/exclude").write_text("/web/node_modules\n")
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", "vite fixture")

        packages = self.helper.root / "installed-packages"
        packages.mkdir()
        fixture = Path(__file__).parent / "fixtures/ui-vite"
        shutil.copy2(fixture / "package.json", packages / "package.json")
        shutil.copy2(fixture / "package-lock.json", packages / "package-lock.json")
        install = subprocess.run([npm, "ci", "--prefix", str(packages), "--ignore-scripts", "--no-audit", "--no-fund"],
                                 capture_output=True, text=True)
        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
        (web / "node_modules").symlink_to(packages / "node_modules", target_is_directory=True)

        with patch.object(self.pc, "WORK", self.helper.root):
            results = self.stage("ui", build_dirs=("web/dist",), frontend_dir="web", agent=VITE_AGENT)
        self.assertEqual(results, ["vite rendered page"])
        self.assertFalse((web / "dist").exists(), "the build came back into the pull request's folder")
        self.assertEqual(git(self.work, "status", "--porcelain"), "")

    def test_other_reviewers_get_no_writable_folder(self):
        self.assertEqual(self.stage("review")[0], "build refused")

    def test_npm_ci_cannot_empty_the_installed_packages(self):
        # The packages are a link in a read-only folder: `npm ci` deletes them through the link and then fails.
        for role in ("ui", "review"):
            self.assertEqual(self.stage(role)[4], "npm changes nothing: true", role)

    def test_a_folder_with_tracked_files_stays_read_only(self):
        (self.work / "web/dist").mkdir()
        (self.work / "web/dist/kept.js").write_text("tracked\n")
        git(self.work, "add", "-f", "web/dist/kept.js")
        git(self.work, "commit", "-qm", "tracked build")
        self.assertEqual(self.stage("ui")[0], "build refused")

    def test_a_folder_that_git_does_not_ignore_stays_read_only(self):
        self.assertEqual(self.stage("ui", build_dirs=("web/src",))[1:3], ["source refused", "new source refused"])

    def test_a_nested_build_folder_is_created_when_its_parent_is_missing(self):
        git(self.work, "check-ignore", "-q", "--", "web/dist/deep/")
        workspace_alias = self.helper.root / "workspace-alias"
        workspace_alias.symlink_to(self.work, target_is_directory=True)
        with patch.object(self.pc, "CFG", SimpleNamespace(ui_build_dirs=("web/dist/deep",), ui_frontend_dir="")):
            folders = self.pc.ui_build_folders("ui", workspace_alias)
        self.assertEqual(folders, [(workspace_alias / "web/dist/deep").resolve()])
        self.assertTrue((self.work / "web/dist/deep").is_dir())

    def test_a_link_out_of_the_folder_stays_read_only(self):
        outside = self.helper.root / "outside"
        outside.mkdir()
        (self.work / "web/dist").symlink_to(outside)
        with patch.object(self.pc, "CFG", SimpleNamespace(ui_build_dirs=("web/dist",))):
            self.assertEqual(self.pc.ui_build_folders("ui", self.work), [])


class Setting(unittest.TestCase):
    def load(self, **ui):
        cfg = config.Cfg()
        cfg.load({"ui": ui}, env={}, near=config.UNSET, fallback=config.UNSET, folder=config.UNSET)
        return cfg.ui_build_dirs

    def test_default_is_the_dist_folder_of_the_frontend(self):
        self.assertEqual(self.load(frontend_dir="web"), ("web/dist",))
        self.assertEqual(self.load(), ("dist",))

    def test_only_folders_inside_the_repository_are_accepted(self):
        self.assertEqual(self.load(build_dirs=["a/out", "b"]), ("a/out", "b"))
        for bad in ("dist", ["/etc"], ["../x"], ["."], [""], [1], [".git/hooks"]):
            with self.assertRaises(SystemExit, msg=str(bad)):
                self.load(build_dirs=bad)


class BlockedShot(unittest.TestCase):
    """A shot that the sandbox made impossible is the chain's fault, not the pull request's."""

    REFUSED = ("- P2 none: THE shot - cannot be produced (PR browser proof: build failed at `EROFS: read-only file "
               "system, mkdir 'web/frontend/dist'`) - add a browser proof scenario")

    @classmethod
    def setUpClass(cls):
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        entry.SharedWorkerEntryTest.setUpClass()

    def blocked(self, findings):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "worktree"
            build = work / "web/frontend/dist"
            vite_temp, vite_cache = (work / "web/frontend/node_modules/.vite-temp",
                                     work / "web/frontend/node_modules/.vite")
            for folder in (build, vite_temp, vite_cache):
                folder.mkdir(parents=True)
            opened = ("web/frontend/dist", str(build), "web/frontend/node_modules/.vite-temp", str(vite_temp),
                      "web/frontend/node_modules/.vite", str(vite_cache))
            verdict = ("FAIL\nhead abc\nFindings:\n" + findings.replace("/work/", f"{work}/")
                       + "\nEarlier findings: - P2 old\nFollow-up: none\nUI VERDICT: FAIL\n")
            with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/frontend/dist",),
                                                           ui_frontend_dir="web/frontend")):
                return pc.shot_blocked_by_sandbox(verdict, work, opened)

    def test_a_refused_write_is_recognized(self):
        self.assertTrue(self.blocked(self.REFUSED))
        self.assertTrue(self.blocked(self.REFUSED.replace(
                "EROFS: read-only file system, mkdir 'web/frontend/dist'",
            "EROFS: read-only file system, open 'web/frontend/node_modules/.vite-temp/vite.config.ts'")))

    def test_a_second_refusal_outside_an_opened_folder_keeps_the_finding(self):
        finding = self.REFUSED.replace(
            "mkdir 'web/frontend/dist'",
            "mkdir 'web/frontend/dist/assets' and EROFS: read-only file system, "
            "open 'web/frontend/src/proof.png'",
        )
        self.assertFalse(self.blocked(finding))

    def test_a_wrapped_second_refusal_outside_an_opened_folder_keeps_the_finding(self):
        finding = (self.REFUSED + "\n  Second refused write: EROFS: read-only file system, "
                   "open '/work/web/frontend/src/proof.png'")
        self.assertFalse(self.blocked(finding))

    def test_a_permission_or_missing_file_inside_an_opened_folder_stays_a_finding(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "worktree"
            build = work / "web/frontend/dist"
            build.mkdir(parents=True)
            readonly = build / "assets.js"
            readonly.write_text("stale")
            readonly.chmod(0o444)
            opened = ("web/frontend/dist", str(build))
            errors = (
                f"EACCES: permission denied, open '{readonly}'",
                f"ENOENT: no such file or directory, open '{build / 'missing.js'}'",
            )
            with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/frontend/dist",),
                                                           ui_frontend_dir="web/frontend")):
                for error in errors:
                    finding = ("FAIL\nhead h0\nFindings:\n- P2 none: THE shot - cannot be produced "
                               f"({error}) - proof failed\n")
                    self.assertFalse(pc.shot_blocked_by_sandbox(finding, work, opened), error)

    def test_a_refusal_through_a_child_link_into_source_stays_a_finding(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "worktree"
            build, source = work / "web/dist", work / "web/src/app.tsx"
            build.mkdir(parents=True)
            source.parent.mkdir(parents=True)
            source.write_text("source\n")
            symlink = build / "symlink"
            symlink.symlink_to("../src/app.tsx")
            hardlink = build / "hardlink"
            os.link(source, hardlink)
            with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/dist",), ui_frontend_dir="")):
                for linked_path in (symlink, hardlink):
                    finding = ("FAIL\nhead h0\nFindings:\n- P2 none: THE shot - cannot be produced "
                               f"(EROFS: read-only file system, open '{linked_path}') - proof failed\n")
                    opened = ("web/dist", str(build))
                    self.assertFalse(pc.shot_blocked_by_sandbox(finding, work, opened), linked_path.name)

    def test_a_full_worktree_vite_cache_alias_is_recognized_when_opened(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work, packages = root / "worktree", root / "private-packages" / "worker" / "node_modules"
            cache = packages / ".vite-temp"
            cache.mkdir(parents=True)
            (work / "web").mkdir(parents=True)
            (work / "web/node_modules").symlink_to(packages, target_is_directory=True)
            failed_path = work / "web/node_modules/.vite-temp/vite.config.ts"
            finding = ("FAIL\nhead h0\nFindings:\n- P2 none: THE shot - cannot be produced "
                       f"(EROFS: read-only file system, open '{failed_path}') - proof failed\n")
            opened = ("web/node_modules/.vite-temp", str(cache))
            with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=(), ui_frontend_dir="web")):
                self.assertTrue(pc.shot_blocked_by_sandbox(finding, work, opened))

    def test_a_vite_cache_symlink_cannot_open_an_unrelated_package(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "worktree"
            entry.make_repo(work)
            packages = root / "frontend-deps" / "worker-copies" / "worker" / "node_modules"
            (packages / "kept").mkdir(parents=True)
            (packages / "kept/index.js").write_text("package\n")
            (work / "web").mkdir()
            (work / "web/node_modules").symlink_to(packages, target_is_directory=True)
            (work / ".git/info/exclude").write_text("/web/node_modules\n")
            (packages / ".vite-temp").symlink_to("kept", target_is_directory=True)
            with patch.object(pc, "WORK", root), patch.object(
                    pc, "CFG", SimpleNamespace(ui_build_dirs=(), ui_frontend_dir="web")):
                opened = pc.ui_build_folders("ui", work)
            self.assertNotIn(packages / "kept", opened, f"non-cache package folder made writable: {opened}")

    def test_a_rejected_build_directory_does_not_count_as_chain_provided(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "worktree"
            entry.make_repo(work)
            (work / "web/src").mkdir(parents=True)
            (work / "web/src/app.tsx").write_text("source\n")
            git(work, "add", "-A")
            git(work, "commit", "--quiet", "-m", "tracked source")
            with patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/src",), ui_frontend_dir="")):
                self.assertEqual(pc.ui_build_folders("ui", work), [])
                verdict = (f"FAIL\nhead h0\nFindings:\n- P2 none: THE shot - cannot be produced "
                           f"(EROFS: read-only file system, open '{work}/web/src/generated.js') - proof failed\n")
                self.assertFalse(pc.shot_blocked_by_sandbox(verdict, work))

    def test_a_non_vite_package_write_stays_a_finding(self):
        finding = self.REFUSED.replace(
            "EROFS: read-only file system, mkdir 'web/frontend/dist'",
            "EROFS: read-only file system, open 'web/frontend/node_modules/kept/index.js'",
        )
        self.assertFalse(self.blocked(finding))

    def test_a_proof_that_writes_to_a_wrong_place_goes_to_the_fixer(self):
        for wrong in ("ENOENT: no such file or directory, mkdir '/work/out/shots'",
                      "EROFS: read-only file system, open '/work/web/frontend/tests/out.png'",
                      "ENOENT: no such file or directory, mkdir '/work/web/frontend/distance'"):
            self.assertFalse(self.blocked(self.REFUSED.replace(
                "EROFS: read-only file system, mkdir 'web/frontend/dist'", wrong)), wrong)

    def test_a_matching_basename_in_an_unrelated_folder_goes_to_the_fixer(self):
        for wrong in ("EROFS: read-only file system, open 'docs/dist/proof.png'",
                      "EROFS: read-only file system, open 'docs/node_modules/.vite-temp/vite.config.ts'"):
            self.assertFalse(self.blocked(self.REFUSED.replace(
                "EROFS: read-only file system, mkdir 'web/frontend/dist'", wrong)), wrong)

    def test_a_full_build_path_under_an_unrelated_parent_goes_to_the_fixer(self):
        wrong = self.REFUSED.replace(
            "mkdir 'web/frontend/dist'", "mkdir '/repo/docs/web/frontend/dist/assets'")
        self.assertFalse(self.blocked(wrong))

    def test_a_prefixed_build_path_does_not_turn_ui_fail_into_stack_down(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "worktree"
            finding = ("- P2 none: THE shot - cannot be produced (ENOENT: no such file or directory, "
                       "mkdir '/repo/docs/web/frontend/dist/assets') - proof failed")

            def run_agent(role, model, brief, cwd, outdir, pr):
                (Path(outdir) / "ui-verdict.md").write_text(
                    f"FAIL\nhead h0\nFindings:\n{finding}\n", encoding="utf-8")
                return {"rc": 0}

            patches = [
                patch.object(pc, "WORK", root),
                patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/frontend/dist",),
                                                           ui_frontend_dir="web/frontend",
                                                           ui_load_per_core_limit=3)),
                patch.object(pc, "UI_STACK", "fixture-stack"),
                patch.object(pc, "pr_info", return_value={"title": "fixture", "body": "", "author": {"login": "owner"}, "files": []}),
                patch.object(pc, "fetch", return_value="main"),
                patch.object(pc, "make_wt", return_value=None),
                patch.object(pc, "wt_for", return_value=work),
                patch.object(pc, "drop_wt", return_value=None),
                patch.object(pc, "read_only_worktree_changed", return_value=False),
                patch.object(pc, "issues_text", return_value=""),
                patch.object(pc, "write_open_issues", return_value=None),
                patch.object(pc, "public_pr_body", return_value=""),
                patch.object(pc, "pr_body_guidance", return_value=""),
                patch.object(pc, "render", return_value="fixture"),
                patch.object(pc, "one_minute_load_per_core", return_value=0.0),
                patch.object(pc, "ui_focus", return_value="fixture"),
                patch.object(pc, "term_shots", return_value="none"),
                patch.object(pc, "term_cmd", return_value="fixture"),
                patch.object(pc, "src_path", return_value="source"),
                patch.object(pc, "screenshot_problems", return_value={}),
                patch.object(pc, "clean_stack", return_value=None),
                patch.object(pc, "ledger", return_value=None),
                patch.object(pc, "sh", return_value=SimpleNamespace(returncode=0, stdout="http://127.0.0.1:1\n", stderr="")),
                patch.object(pc, "run_agent", side_effect=run_agent),
            ]
            with ExitStack() as stack:
                for item in patches:
                    stack.enter_context(item)
                result = pc.ui_review(7, 1, "h0", SimpleNamespace(ui_model="fixture", no_post=True))
        self.assertEqual(result[0], "FAIL")

    def test_a_sandbox_refusal_is_stack_down_when_the_screenshot_is_missing(self):
        pc = entry.SharedWorkerEntryTest.pc
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "worktree"
            finding = ("- P2 none: THE shot - cannot be produced (EROFS: read-only file system, "
                       "open '/repo/web/frontend/dist/assets.js') - proof failed")

            def run_agent(role, model, brief, cwd, outdir, pr):
                (Path(outdir) / "ui-verdict.md").write_text(
                    f"FAIL\nhead h0\nFindings:\n{finding}\n", encoding="utf-8")
                return {"rc": 0, "_ui_sandbox_blocked": True}

            patches = [
                patch.object(pc, "WORK", root),
                patch.object(pc, "CFG", SimpleNamespace(ui_build_dirs=("web/frontend/dist",),
                                                           ui_frontend_dir="web/frontend",
                                                           ui_load_per_core_limit=3)),
                patch.object(pc, "UI_STACK", "fixture-stack"),
                patch.object(pc, "pr_info", return_value={"title": "fixture", "body": "", "author": {"login": "owner"}, "files": []}),
                patch.object(pc, "fetch", return_value="main"),
                patch.object(pc, "make_wt", return_value=None),
                patch.object(pc, "wt_for", return_value=work),
                patch.object(pc, "drop_wt", return_value=None),
                patch.object(pc, "read_only_worktree_changed", return_value=False),
                patch.object(pc, "issues_text", return_value=""),
                patch.object(pc, "write_open_issues", return_value=None),
                patch.object(pc, "public_pr_body", return_value=""),
                patch.object(pc, "pr_body_guidance", return_value=""),
                patch.object(pc, "render", return_value="fixture"),
                patch.object(pc, "one_minute_load_per_core", return_value=0.0),
                patch.object(pc, "ui_focus", return_value="fixture"),
                patch.object(pc, "term_shots", return_value="none"),
                patch.object(pc, "term_cmd", return_value="fixture"),
                patch.object(pc, "src_path", return_value="source"),
                patch.object(pc, "screenshot_problems", return_value={"proof.png": "missing"}),
                patch.object(pc, "clean_stack", return_value=None),
                patch.object(pc, "ledger", return_value=None),
                patch.object(pc, "sh", return_value=SimpleNamespace(returncode=0, stdout="http://127.0.0.1:1\n", stderr="")),
                patch.object(pc, "run_agent", side_effect=run_agent),
            ]
            with ExitStack() as stack:
                for item in patches:
                    stack.enter_context(item)
                result = pc.ui_review(7, 1, "h0", SimpleNamespace(ui_model="fixture", no_post=True))
        self.assertEqual(result[0], "STACK-DOWN")

    def test_a_path_that_the_reviewer_shortened_is_not_assumed_to_be_opened(self):
        full = "EROFS: read-only file system, mkdir 'web/frontend/dist'"
        for short in ("mkdir .../frontend/dist", "mkdir '\u2026/frontend/dist/assets'",
                      "open '.../frontend/node_modules/.vite-temp/vite.config.ts'"):
            self.assertFalse(self.blocked(self.REFUSED.replace(
                full, f"EROFS: read-only file system, {short}")), short)

    def test_a_missing_scenario_stays_a_finding(self):
        self.assertFalse(self.blocked("- P2 none: THE shot - cannot be produced (no changed tests/*.mjs file) - add a browser proof"))

    def test_a_second_finding_keeps_the_failure(self):
        self.assertFalse(self.blocked(self.REFUSED + "\n- P1 app.tsx:3: the button is cut off"))


if __name__ == "__main__":
    unittest.main()
