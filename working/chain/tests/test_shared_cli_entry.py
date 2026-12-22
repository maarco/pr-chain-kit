"""Run the normal split-manifest auto entry with a no-network GitHub shim."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROPOSED = ROOT / "docs" / "specs" / "github-coordination" / "proposed"


class SharedCliEntryTests(unittest.TestCase):
    def test_auto_dry_run_uses_split_graph_without_network_or_writes(self):
        with tempfile.TemporaryDirectory(prefix="shared-cli-entry-") as temp:
            scratch = Path(temp)
            config_dir = scratch / "config"
            shutil.copytree(PROPOSED, config_dir)

            settings_path = config_dir / "settings.json"
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            settings["repo"]["slug"] = "example/project"
            settings["repo"]["checkout"] = str(ROOT)
            settings["paths"]["work"] = str(scratch / "work")
            settings["paths"]["worktree_root"] = str(scratch / "worktrees")
            settings["paths"]["lane_root"] = str(scratch / "worktrees")

            calls = scratch / "gh-calls.jsonl"
            gh = scratch / "gh-fake"
            gh.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "args=sys.argv[1:]\n"
                "with open(os.environ['FAKE_GH_CALLS'], 'a') as log:\n"
                " log.write(json.dumps(args) + '\\n')\n"
                "if args[:2] == ['auth', 'token']:\n"
                " raise SystemExit(1)\n"
                "if args[:2] == ['api', 'graphql']:\n"
                " print(json.dumps({'data': {'repository': {'pullRequests': {"
                "'nodes': [], 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}))\n"
                " raise SystemExit(0)\n"
                "if args[:1] == ['api']:\n"
                " print('HTTP/1.1 200 OK\\nETag: \\\"empty\\\"\\n\\n[]')\n"
                " raise SystemExit(0)\n"
                "print('unexpected GitHub command in dry-run', file=sys.stderr)\n"
                "raise SystemExit(2)\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            settings.setdefault("tools", {})["gh"] = str(gh)
            settings_path.write_text(json.dumps(settings), encoding="utf-8")

            env = os.environ.copy()
            env["PR_CHAIN_CONFIG"] = str(config_dir / "config.example.json")
            env["PR_CHAIN_STATE_DIR"] = str(scratch / "github-state")
            env["FAKE_GH_CALLS"] = str(calls)
            env.pop("KIT_WORK", None)
            env.pop("KIT_CHECKOUT", None)
            env.pop("PR_CHAIN_WT_ROOT", None)
            result = subprocess.run(
                [str(ROOT / "bin" / "pr-chain"), "auto", "--dry-run", "--count", "1"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertIn("[shared_intake_stop] go", result.stdout)
            self.assertIn("[shared_select] none", result.stdout)
            self.assertIn("[shared_scout] skipped", result.stdout)
            self.assertIn("RESULT: [('auto 1', 'IDLE')]", result.stdout)
            recorded = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertTrue(recorded)
            self.assertTrue(
                all(call[:2] == ["auth", "token"] or call[:1] == ["api"] for call in recorded),
                recorded,
            )

            calls_before_zero = calls.read_text().splitlines()
            zero = subprocess.run(
                [str(ROOT / "bin" / "pr-chain"), "auto", "--dry-run", "--count", "0"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(zero.returncode, 0, zero.stderr + zero.stdout)
            self.assertIn("RESULT: no free PR, issue, or scout work", zero.stdout)
            self.assertNotIn("[shared_intake_stop] go", zero.stdout)
            self.assertEqual(calls.read_text().splitlines(), calls_before_zero)

    def test_normal_auto_uses_shared_priority_and_no_build_keeps_pr_work(self):
        with tempfile.TemporaryDirectory(prefix="shared-auto-policy-") as temp:
            scratch = Path(temp)
            slug = "fixture/loop-policy"
            bare, seed, checkout = scratch / "origin.git", scratch / "seed", scratch / "checkout"

            def git(*args, cwd=None, env=None):
                return subprocess.run(["git", *map(str, args)], cwd=cwd, env=env, check=True,
                                      text=True, capture_output=True).stdout.strip()

            git("init", "--quiet", "--bare", "--initial-branch=main", bare)
            git("init", "--quiet", "-b", "main", seed)
            git("-C", seed, "config", "user.name", "fixture")
            git("-C", seed, "config", "user.email", "fixture@example.invalid")
            (seed / "README.md").write_text("fixture\n", encoding="utf-8")
            git("-C", seed, "add", "README.md")
            git("-C", seed, "commit", "--quiet", "-m", "fixture base")
            git("-C", seed, "remote", "add", "origin", bare)
            git("-C", seed, "push", "--quiet", "origin", "main")
            git("clone", "--quiet", bare, checkout)
            git("-C", checkout, "remote", "set-url", "origin", f"git@github.com:{slug}.git")

            ssh = scratch / "fixture-ssh"
            ssh.write_text(
                "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  *git-upload-pack*) exec git-upload-pack \"$PR_CHAIN_TEST_BARE\" ;;\n"
                "  *git-receive-pack*) exec git-receive-pack \"$PR_CHAIN_TEST_BARE\" ;;\n"
                "  *) echo unsupported fixture transport >&2; exit 2 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            ssh.chmod(0o755)

            # The normal CLI gets one p1 issue and one p3 PR. It must choose the
            # issue first, then keep the PR eligible when issue building is off.
            gh = scratch / "gh-fake"
            gh.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                f"slug={slug!r}\n"
                "args=sys.argv[1:]\n"
                "issue={'number':17,'title':'urgent fixture','body':'Repro: run the fixture','state':'OPEN',"
                "'state_reason':None,'labels':[{'name':'bug'},{'name':'priority/p1'}],"
                "'assignees':[],'user':{'login':'fixture'},'created_at':'2026-01-01T00:00:00Z'}\n"
                "pr={'number':71,'title':'lower priority fixture','body':'','state':'open','draft':False,"
                "'user':{'login':'fixture'},'labels':[{'name':'priority/p3'}],"
                "'head':{'repo':{'full_name':slug},'ref':'topic/lower','sha':'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'},"
                "'base':{'repo':{'full_name':slug},'ref':'main'},'updated_at':'2026-01-01T00:00:00Z'}\n"
                "pr_view={'number':71,'title':pr['title'],'body':'','state':'OPEN','headRefName':'topic/lower',"
                "'headRefOid':pr['head']['sha'],'baseRefName':'main','author':{'login':'fixture'},"
                "'closingIssuesReferences':[],'reviewDecision':None,'labels':pr['labels']}\n"
                "def emit(value): print(json.dumps(value))\n"
                "def emit_include(value): print('HTTP/1.1 200 OK\\nETag: \\\"fixture\\\"\\n\\n'+json.dumps(value))\n"
                "if args[:2]==['auth','token']: print('fixture-token'); raise SystemExit(0)\n"
                "if args[:2]==['pr','view']: emit(pr_view); raise SystemExit(0)\n"
                "if args[:2]==['issue','view']: emit(issue); raise SystemExit(0)\n"
                "if args[:2]==['api','graphql']:\n"
                " emit({'data':{'repository':{'pullRequests':{'nodes':[{'number':71,'reviewDecision':None,"
                "'mergeStateStatus':'CLEAN','closingIssuesReferences':{'nodes':[]}}],"
                "'pageInfo':{'hasNextPage':False,'endCursor':None}},"
                "'issues':{'nodes':[{'number':17,'issueDependenciesSummary':{'blockedBy':0}}],"
                "'pageInfo':{'hasNextPage':False,'endCursor':None}}}}}); raise SystemExit(0)\n"
                "if args[:1]==['api']:\n"
                " path=next((x for x in args[1:] if x=='user' or x.startswith('repos/') or x=='rate_limit'),'')\n"
                " if path=='user': emit({'login':'fixture'}); raise SystemExit(0)\n"
                " if path=='rate_limit': emit({'resources':{'core':{'remaining':5000,'limit':5000,'reset':0},"
                "'graphql':{'remaining':5000,'limit':5000,'reset':0}}}); raise SystemExit(0)\n"
                " if path.startswith('repos/'+slug+'/pulls?'): value=[pr]\n"
                " elif path.startswith('repos/'+slug+'/issues?'): value=[issue]\n"
                " elif path=='repos/'+slug+'/issues/17': value=issue\n"
                " else: print('unexpected fixture API '+path,file=sys.stderr); raise SystemExit(2)\n"
                " if '-i' in args: emit_include(value)\n"
                " else: emit(value)\n"
                " raise SystemExit(0)\n"
                "print('unexpected fixture command '+repr(args),file=sys.stderr); raise SystemExit(2)\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)

            config_dir = scratch / "config"
            shutil.copytree(PROPOSED, config_dir)
            settings_path = config_dir / "settings.json"
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            settings["repo"].update(slug=slug, checkout=str(checkout), default_branch="main", python=sys.executable)
            settings["accounts"].update(authors=["fixture"], trusted=["fixture"])
            settings["paths"].update(work=str(scratch / "work"), worktree_root=str(scratch / "worktrees"),
                                     lane_root=str(scratch / "worktrees"))
            settings["tools"]["gh"] = str(gh)
            settings["updates"]["enabled"] = False
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            workflow_path = config_dir / "workflow.json"
            workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
            workflow["ownership_verification"]["wait_seconds"] = 0
            workflow["parallel_services"]["heartbeat"]["interval_seconds"] = 3600
            workflow["parallel_services"]["checkpoint"]["interval_seconds"] = 3600
            # Exercise the normal graph through selection and ownership, but stop
            # before any builder or reviewer agent can run.
            workflow["nodes"]["shared_build"]["settings"]["enabled"] = False
            workflow["nodes"]["start_run"]["settings"]["enabled"] = False
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
            environment_path = config_dir / "environments.json"
            environments = json.loads(environment_path.read_text(encoding="utf-8"))
            environments["discovery"]["enabled"] = False
            environments["records"] = []
            environment_path.write_text(json.dumps(environments), encoding="utf-8")

            env = os.environ.copy()
            env.update({
                "PR_CHAIN_CONFIG": str(config_dir / "config.example.json"),
                "PR_CHAIN_STATE_DIR": str(scratch / "github-state"),
                "PR_CHAIN_TEST_BARE": str(bare),
                "PR_CHAIN_ENVIRONMENT_ID": "shared-auto-policy-test",
                "GIT_SSH_COMMAND": str(ssh),
                "GIT_SSH_VARIANT": "ssh",
                "GIT_ALLOW_PROTOCOL": "file:ssh",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "PYTHONDONTWRITEBYTECODE": "1",
            })
            for name in ("KIT_WORK", "KIT_CHECKOUT", "PR_CHAIN_WT_ROOT"):
                env.pop(name, None)

            def auto(*extra):
                return subprocess.run(
                    [str(ROOT / "bin" / "pr-chain"), "auto", "--dry-run", "--count", "1", *extra],
                    cwd=ROOT, env=env, text=True, capture_output=True, timeout=30, check=False,
                )

            urgent = auto()
            self.assertEqual(urgent.returncode, 0, urgent.stderr + urgent.stdout)
            self.assertIn("[shared_select] issue", urgent.stdout)

            no_build = Path(settings["paths"]["work"]) / "NO-BUILD"
            no_build.parent.mkdir(parents=True, exist_ok=True)
            no_build.touch()
            pr_result = auto()
            self.assertEqual(pr_result.returncode, 0, pr_result.stderr + pr_result.stdout)
            self.assertIn("[shared_select] pr", pr_result.stdout)


if __name__ == "__main__":
    unittest.main()
