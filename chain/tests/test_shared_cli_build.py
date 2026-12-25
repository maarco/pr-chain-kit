"""Build an issue through the shipped CLI using a real worker and a local GitHub fixture."""
from __future__ import annotations

import fcntl
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs/specs/github-coordination/proposed"
SLUG = "fixture/example"
ISSUE = {"number": 34, "title": "recover work", "body": "Save the work.", "state": "OPEN",
         "labels": [{"name": "bug"}], "assignees": [], "updatedAt": "2026-01-01T00:00:00Z"}


def fake_gh(args, state):
    """Respond only to fixture reads and supported control-plane writes."""
    if args[:2] == ["auth", "token"]:
        return "fixture-token"
    if args[:2] == ["issue", "view"]:
        return {**ISSUE, "state": state.get("issue_state", "OPEN")}
    if args[:2] == ["issue", "list"]:
        return [ISSUE]
    if args[:2] == ["issue", "comment"]:
        text = Path(args[args.index("--body-file") + 1]).read_text()
        rows = state.setdefault("34/comments", [])
        row = {"id": len(rows) + 1, "body": text, "user": {"login": "fixture"},
               "html_url": f"https://github.com/{SLUG}/issues/34#issuecomment-{len(rows) + 1}"}
        rows.append(row)
        return row["html_url"]
    if args[:2] == ["issue", "close"]:
        state["issue_state"] = "CLOSED"
        return ""
    if args[:2] == ["pr", "list"]:
        return state["pulls"]
    if args[:2] == ["pr", "create"]:
        if state["pulls"]:
            raise RuntimeError("duplicate draft creation")
        body = Path(args[args.index("--body-file") + 1]).read_text()
        branch = args[args.index("--head") + 1]
        tip = subprocess.check_output(["git", "--git-dir", os.environ["FIXTURE_BARE"], "rev-parse", branch],
                                      text=True).strip()
        state["pulls"].append({"number": 101, "body": body, "state": "OPEN", "isDraft": "--draft" in args,
                               "headRefName": branch, "headRefOid": tip, "baseRefName": "main", "isCrossRepository": False,
                               "author": {"login": "fixture"}, "closingIssuesReferences": [
                                   {"number": 34, "repository": {"nameWithOwner": SLUG}}]})
        return f"https://github.com/{SLUG}/pull/101"
    if args[:2] == ["pr", "view"] and state["pulls"]:
        return state["pulls"][0]
    if not args or args[0] != "api":
        raise RuntimeError(f"unexpected fixture command {args[:3]}")
    endpoint = next((v for v in args if v.startswith("repos/") or v in {"graphql", "user"}), "")
    path = endpoint.split("?")[0].removeprefix(f"repos/{SLUG}/")
    method = args[args.index("--method") + 1] if "--method" in args else "GET"
    payload = json.load(sys.stdin) if "--input" in args else {}
    if path == "user":
        return {"login": "fixture"}
    if path == "graphql":
        rows = [{"number": pr["number"], "closingIssuesReferences": {"nodes": pr["closingIssuesReferences"]}}
                for pr in state["pulls"]]
        issues = ([{"number": ISSUE["number"], "issueDependenciesSummary": {"blockedBy": 0}}]
                  if state.get("issue_state", "OPEN") == "OPEN" else [])
        return {"data": {"repository": {
            "pullRequests": {"nodes": rows, "pageInfo": {"hasNextPage": False}},
            "issues": {"nodes": issues, "pageInfo": {"hasNextPage": False, "endCursor": None}},
        }}}
    if path in {"pulls", "pulls/101"}:
        repo = {"full_name": SLUG}
        rows = [{"number": p["number"], "title": "fix recovery", "state": "open", "draft": p["isDraft"],
                 "body": p["body"], "user": p["author"], "labels": [],
                 "head": {"repo": repo, "ref": p["headRefName"], "sha": p["headRefOid"]},
                 "base": {"repo": repo, "ref": "main"}, "html_url": f"https://github.com/{SLUG}/pull/101"}
                for p in state["pulls"]]
        return rows if path == "pulls" else rows[0]
    if path.startswith("issues/comments/") and method == "PATCH":
        comment_id = int(path.rsplit("/", 1)[1])
        for key, rows in state.items():
            if key.endswith("/comments") and isinstance(rows, list):
                for row in rows:
                    if row.get("id") == comment_id:
                        row["body"] = payload["body"]
                        return row
    if path == "issues":
        return []
    if path == f"issues/{ISSUE['number']}" and method == "GET":
        return {**ISSUE, "state": state.get("issue_state", "OPEN")}
    if path.startswith("labels/"):
        return {"name": unquote(path.removeprefix("labels/"))}
    if path.startswith("issues/"):
        _, number, kind = path.split("/", 2)
        key = number + "/" + kind.split("/")[0]
        if kind.startswith("labels/") and method == "DELETE":
            label = unquote(kind.removeprefix("labels/"))
            state[key] = [row for row in state[key] if row["name"] != label]
            return {}
        rows = state.setdefault(key, [])
        if method == "POST" and kind == "comments":
            row = {"id": 1 + sum(len(v) for k, v in state.items() if k.endswith("/comments")), "body": payload["body"],
                   "user": {"login": "fixture"}}
            rows.append(row)
            return row
        if method == "POST" and kind == "labels":
            for name in payload["labels"]:
                if {"name": name} not in rows:
                    rows.append({"name": name})
        if method == "POST" and kind == "issue-field-values":
            values = {v["issue_field_id"]: v["value"] for v in rows}
            values.update((v["field_id"], v["value"]) for v in payload["issue_field_values"])
            state[key] = rows = [{"issue_field_id": k, "value": v} for k, v in values.items()]
        if kind in {"labels", "comments", "issue-field-values"}:
            return rows
    raise RuntimeError(f"unexpected fixture request {method} {path}")


def transport(args):
    if args[0] == "ssh":
        program, target = shlex.split(args[-1])
        if program not in {"git-upload-pack", "git-receive-pack"} or target.strip("/") != SLUG + ".git":
            raise SystemExit("unrecognized Git fixture target")
        if os.environ.get("FIXTURE_OFFLINE") == "1":
            if log_path := os.environ.get("FIXTURE_TRANSPORT_LOG"):
                with Path(log_path).open("a") as log:
                    print(f"{program} {target}", file=log)
            print("fixture remote unavailable", file=sys.stderr)
            raise SystemExit(1)
        os.execvp(program, [program, os.environ["FIXTURE_BARE"]])
    state_path = Path(os.environ["FIXTURE_GITHUB"])
    args = args[1:]
    barrier = os.environ.get("FIXTURE_BARRIER")
    with state_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(state_path.read_text())
        try:
            value = fake_gh(args, state)
        except Exception as exc:
            with state_path.with_suffix(".errors").open("a") as log:
                print(str(exc), file=log)
            raise
        pending = state_path.with_suffix(".writing")
        pending.write_text(json.dumps(state))
        pending.replace(state_path)
        if args[:2] == ["pr", "create"]:
            # GitHub accepted the request. Drop its response on the way back.
            print("fixture connection closed after draft creation", file=sys.stderr)
            raise SystemExit(1)
    if barrier and args[:2] == ["pr", "list"] and state.get("34/comments") and not state["pulls"]:
        gate = Path(barrier)
        gate.with_suffix(".claimed").touch()
        deadline = time.monotonic() + 120
        while not gate.exists():
            if time.monotonic() > deadline:
                raise SystemExit("fixture timed out waiting for the second controller")
            time.sleep(0.05)
    if barrier and isinstance(value, dict) and "confirmed checkpoint for issue #34" in value.get("body", ""):
        for match in re.finditer(r"checkpoint `([0-9a-f]{40})`", value["body"]):
            saved = subprocess.run(["git", "--git-dir", os.environ["FIXTURE_BARE"], "show",
                                    match[1] + ":working/pending.txt"], check=False, capture_output=True, text=True)
            if saved.returncode == 0 and saved.stdout == "scratch\n":
                gate = Path(barrier)
                gate.with_suffix(".checkpoint-accepted").write_text(match[1])
                deadline = time.monotonic() + 135
                while not gate.with_suffix(".disconnect").exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                break
    if "-i" in args or "--include" in args:
        print("HTTP/1.1 200 OK\n")
    if "--slurp" in args:
        value = [value]
    print(value if isinstance(value, str) else json.dumps(value))


@unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"), "requires Linux Bubblewrap")
class SharedBuildCLI(unittest.TestCase):
    def test_fixture_updates_a_published_status_comment(self):
        state = {"34/comments": [{"id": 1, "body": "before", "user": {"login": "fixture"}}]}
        previous = sys.stdin
        try:
            sys.stdin = io.StringIO('{"body":"after"}')
            row = fake_gh(["api", f"repos/{SLUG}/issues/comments/1", "--method", "PATCH", "--input", "-"], state)
        finally:
            sys.stdin = previous
        self.assertEqual((row["body"], state["34/comments"][0]["body"]), ("after", "after"))

    def test_checkpoint_barrier_accepts_a_later_checkpoint_in_an_edited_comment(self):
        with tempfile.TemporaryDirectory(prefix="checkpoint-barrier-") as directory:
            root = Path(directory)
            bare, checkout = root / "origin.git", root / "checkout"
            env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_AUTHOR_NAME="fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                       GIT_COMMITTER_NAME="fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], env=env, check=True,
                           capture_output=True, text=True)
            subprocess.run(["git", "init", "-b", "main", str(checkout)], env=env, check=True,
                           capture_output=True, text=True)
            (checkout / "working").mkdir()
            (checkout / "working" / "pending.txt").write_text("scratch\n")
            subprocess.run(["git", "-C", str(checkout), "add", "working/pending.txt"], env=env, check=True,
                           capture_output=True, text=True)
            subprocess.run(["git", "-C", str(checkout), "-c", "user.name=fixture", "-c",
                            "user.email=fixture@example.invalid", "commit", "-m", "checkpoint"], env=env,
                           check=True, capture_output=True, text=True)
            subprocess.run(["git", "-C", str(checkout), "push", str(bare), "HEAD:refs/heads/main"], env=env,
                           check=True, capture_output=True, text=True)
            checkpoint = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], env=env,
                                                 text=True).strip()
            body = ("confirmed checkpoint for issue #34\ncheckpoint `" + "f" * 40 + "`\n"
                    "confirmed checkpoint for issue #34\n" + f"checkpoint `{checkpoint}`")
            state_path, gate = root / "github.json", root / "continue"
            state_path.write_text(json.dumps({"34/comments": [
                {"id": 1, "body": "starting build", "user": {"login": "fixture"}},
            ]}))
            gate.with_suffix(".disconnect").touch()
            keys = ("FIXTURE_GITHUB", "FIXTURE_BARE", "FIXTURE_BARRIER")
            previous = {key: os.environ.get(key) for key in keys}
            stdin, stdout = sys.stdin, sys.stdout
            try:
                os.environ.update(FIXTURE_GITHUB=str(state_path), FIXTURE_BARE=str(bare), FIXTURE_BARRIER=str(gate))
                sys.stdin = io.StringIO(json.dumps({"body": body}))
                sys.stdout = io.StringIO()
                transport(["gh", "api", f"repos/{SLUG}/issues/comments/1", "--method", "PATCH", "--input", "-"])
            finally:
                sys.stdin, sys.stdout = stdin, stdout
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            self.assertEqual(gate.with_suffix(".checkpoint-accepted").read_text(), checkpoint)

    def test_preflight_closes_resolved_issue_before_starting_builder(self):
        self._preflight_end_to_end(review_fails=False)

    def test_failed_preflight_parks_shared_retry_without_building(self):
        self._preflight_end_to_end(review_fails=True)

    def _preflight_end_to_end(self, *, review_fails):
        with tempfile.TemporaryDirectory(prefix="shared-preflight-close-") as directory:
            root = Path(directory)
            work, checkout, bare = root / "work", root / "checkout", root / "origin.git"
            config = root / "config"
            shutil.copytree(TEMPLATE, config)
            gh = root / "gh"
            prefix = shlex.join([sys.executable, str(Path(__file__).resolve())])
            gh.write_text(f'#!/bin/sh\nexec {prefix} gh "$@"\n')
            gh.chmod(0o755)
            database = root / "github.json"
            database.write_text('{"pulls":[]}')
            env = {
                "PATH": str(root) + os.pathsep + os.defpath, "HOME": str(root / "home"),
                "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                "GIT_SSH_COMMAND": prefix + " ssh", "GIT_SSH_VARIANT": "ssh", "GIT_ALLOW_PROTOCOL": "file:ssh",
                "PR_CHAIN_CONFIG": str(config / "config.example.json"), "PR_CHAIN_STATE_DIR": str(root / "state"),
                "PR_CHAIN_ENVIRONMENT_ID": "close-fixture", "FIXTURE_GITHUB": str(database), "FIXTURE_BARE": str(bare),
            }
            Path(env["HOME"]).mkdir()

            def git(*args):
                return subprocess.check_output(["git", *map(str, args)], env=env, text=True, stderr=subprocess.PIPE)

            git("init", "--bare", "-b", "main", bare)
            git("clone", bare, checkout)
            (checkout / "fixture-review").write_text(
                'printf \'%s\\n\' \'{"outcome":"CLOSE_FIXED","explanation":"Already fixed.",'
                '"evidence":[{"reference":"README","finding":"The behavior exists."}],'
                '"unverified":[],"related_issue":null,"related_pr":null,"comment":"Fixed in README."}\' '
                '> "$(dirname "$1")/decision.json"\n')
            (checkout / "README").write_text("Existing behavior.\n")
            if review_fails:
                (checkout / "fixture-review").write_text("exit 1\n")
            git("-C", checkout, "add", ".")
            git("-C", checkout, "commit", "-m", "fixture base")
            git("-C", checkout, "push", "origin", "main")
            git("-C", checkout, "remote", "set-url", "origin", f"git@github.com:{SLUG}.git")

            settings_path = config / "settings.json"
            settings = json.loads(settings_path.read_text())
            settings["repo"].update(slug=SLUG, checkout=str(checkout), python=sys.executable)
            settings["paths"].update(work=str(work), lane_root=str(root / "lanes"), worktree_root=str(root / "wt"))
            settings["tools"]["gh"] = str(gh)
            settings["accounts"].update(authors=["fixture"], trusted=["fixture"])
            settings_path.write_text(json.dumps(settings))
            workflow_path = config / "workflow.json"
            workflow = json.loads(workflow_path.read_text())
            workflow["ownership_verification"]["wait_seconds"] = 0
            workflow["nodes"]["shared_build"]["settings"]["minimum_free_disk_gb"] = 0
            workflow_path.write_text(json.dumps(workflow))
            models_path = config / "models.json"
            models = json.loads(models_path.read_text())
            models["commands"]["fixture-review"] = "/bin/sh /workspace/fixture-review <brief.md>"
            models["role_models"]["review"] = "cmd:fixture-review"
            models_path.write_text(json.dumps(models))

            # The limits here only end a hang: one run takes about 90 seconds on a host at four times its cores (#781).
            result = subprocess.run([str(ROOT / "bin/pr-chain"), "issue", "34"], env=env, cwd=checkout,
                                    text=True, capture_output=True, timeout=300, check=False)
            state = json.loads(database.read_text())
            errors = database.with_suffix(".errors")
            detail = result.stdout + result.stderr + (errors.read_text() if errors.exists() else "")
            self.assertEqual(result.returncode, 0, detail)
            if review_fails:
                record = json.loads(git("--git-dir", bare, "show", "refs/heads/pr-chain-state/issue-34:record.json"))
                self.assertEqual(record["lifecycle"], "waiting", detail)
                self.assertTrue(record["wake_condition"].startswith("build-error-until:"), detail)
                self.assertNotEqual(state.get("issue_state"), "CLOSED", detail)
                self.assertFalse(state["pulls"], detail)
                self.assertIn("RESULT: BUILD-ERROR", result.stdout, detail)
                other_env = dict(env, PR_CHAIN_ENVIRONMENT_ID="second-controller",
                                 PR_CHAIN_STATE_DIR=str(root / "state-two"))
                other = subprocess.run([str(ROOT / "bin/pr-chain"), "issue", "34"], env=other_env, cwd=checkout,
                                       text=True, capture_output=True, timeout=300, check=False)
                other_detail = other.stdout + other.stderr
                self.assertIn("retry cooldown", other_detail)
                self.assertIn("RESULT: CLAIMED", other_detail)
                self.assertNotIn("review local worker start", other_detail)
                after = json.loads(git("--git-dir", bare, "show", "refs/heads/pr-chain-state/issue-34:record.json"))
                self.assertEqual(after["generation"], record["generation"])
                self.assertEqual(after["wake_condition"], record["wake_condition"])
                return
            self.assertEqual(state.get("issue_state"), "CLOSED", detail)
            self.assertFalse(state["pulls"], detail)
            self.assertTrue(any("The behavior exists." in row["body"] for row in state["34/comments"]), detail)
            self.assertIn("RESULT: CLOSED", result.stdout, detail)

    def test_crashed_builder_resumes_on_another_controller_and_opens_one_draft(self):
        with tempfile.TemporaryDirectory(prefix="shared-build-cli-") as directory:
            root = Path(directory)
            work, checkout, bare = root / "work", root / "checkout", root / "origin.git"
            config = root / "config"
            shutil.copytree(TEMPLATE, config)
            gh = root / "gh"
            prefix = shlex.join([sys.executable, str(Path(__file__).resolve())])
            gh.write_text(f'#!/bin/sh\nexec {prefix} gh "$@"\n')
            gh.chmod(0o755)
            database = root / "github.json"
            database.write_text('{"pulls":[]}')
            env = {
                "PATH": str(root) + os.pathsep + os.defpath, "HOME": str(root / "home"),
                "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                "GIT_SSH_COMMAND": prefix + " ssh", "GIT_SSH_VARIANT": "ssh", "GIT_ALLOW_PROTOCOL": "file:ssh",
                "PR_CHAIN_CONFIG": str(config / "config.example.json"), "PR_CHAIN_STATE_DIR": str(root / "state"),
                "PR_CHAIN_ENVIRONMENT_ID": "build-fixture", "FIXTURE_GITHUB": str(database), "FIXTURE_BARE": str(bare),
            }
            Path(env["HOME"]).mkdir()
            def git(*args):
                return subprocess.check_output(["git", *map(str, args)], env=env, text=True, stderr=subprocess.PIPE)
            git("init", "--bare", "-b", "main", bare)
            git("clone", bare, checkout)
            (checkout / "fixture-build").write_text(
                'set -eu\n'
                'if test ! -e pending.txt; then\n'
                '  echo staged > tracked.txt; git add tracked.txt; echo working > tracked.txt\n'
                '  echo scratch > pending.txt; sleep 45; exit 81\n'
                'fi\n'
                'test "$(git show :tracked.txt)" = staged\n'
                'test "$(cat tracked.txt)" = working\n'
                'test "$(cat pending.txt)" = scratch\n'
                'mkdir -p tests\n'
                'printf "test -e recovered.txt\\n" > tests/recovery.sh\n'
                'if sh tests/recovery.sh; then exit 1; fi\n'
                'git add tests/recovery.sh\ngit commit -qm "test recovery"\n'
                'echo restored > recovered.txt\nsh tests/recovery.sh\n'
                'git add recovered.txt tracked.txt pending.txt\ngit commit -qm "fix recovery"\n'
                'printf "BUILT\\n" > "$(dirname "$1")/build-report.md"\n')
            (checkout / "tracked.txt").write_text("base\n")
            (checkout / "fixture-review").write_text(
                'printf \'%s\\n\' \'{"outcome":"BUILD","explanation":"Work remains.",'
                '"evidence":[{"reference":"tracked.txt","finding":"The issue remains."}],'
                '"unverified":[],"related_issue":null,"related_pr":null,"comment":""}\' '
                '> "$(dirname "$1")/decision.json"\n')
            git("-C", checkout, "add", ".")
            git("-C", checkout, "commit", "-m", "fixture base")
            git("-C", checkout, "push", "origin", "main")
            git("-C", checkout, "remote", "set-url", "origin", f"git@github.com:{SLUG}.git")

            def read(name):
                return json.loads((config / (name + ".json")).read_text())
            def write(name, value):
                (config / (name + ".json")).write_text(json.dumps(value))
            settings = read("settings")
            settings["repo"].update(slug=SLUG, checkout=str(checkout), python=sys.executable)
            settings["paths"].update(work=str(work), lane_root=str(root / "lanes"), worktree_root=str(root / "wt"))
            settings["tools"]["gh"] = str(gh)
            settings["accounts"].update(authors=["fixture"], trusted=["fixture"])
            # The fake GitHub has no limits, so no call waits for its turn: the time limits below only catch a hang.
            settings["tuning"] = json.loads((ROOT / "chain/tests/test-settings.json").read_text())["tuning"]
            write("settings", settings)
            workflow = read("workflow")
            workflow["ownership_verification"]["wait_seconds"] = 0
            services = workflow["parallel_services"]
            interval = 15 * 60
            services["heartbeat"].update(interval_seconds=interval, missed_before_stale=3)
            services["checkpoint"].update(interval_seconds=3, allow_untracked=["pending.txt"])
            workflow["nodes"]["start_run"]["settings"]["enabled"] = False
            workflow["nodes"]["shared_build"]["settings"]["minimum_free_disk_gb"] = 0
            write("workflow", workflow)
            models = read("models")
            models["commands"]["fixture-build"] = "/bin/sh /workspace/fixture-build <brief.md>"
            models["role_models"]["build"] = "cmd:fixture-build"
            models["commands"]["fixture-review"] = "/bin/sh /workspace/fixture-review <brief.md>"
            models["role_models"]["review"] = "cmd:fixture-review"
            write("models", models)
            github = read("github")
            github.update(claim_field_id=1, worker_field_id=2, pr_field_id=3)
            write("github", github)

            second_checkout = root / "other-checkout"
            git("clone", bare, second_checkout)
            git("-C", second_checkout, "remote", "set-url", "origin", f"git@github.com:{SLUG}.git")
            second_config = root / "other-config"
            shutil.copytree(config, second_config)
            second_settings = read("settings")
            second_settings["repo"]["checkout"] = str(second_checkout)
            second_settings["paths"].update(work=str(root / "other-work"), lane_root=str(root / "other-lanes"),
                                            worktree_root=str(root / "other-wt"))
            (second_config / "settings.json").write_text(json.dumps(second_settings))
            other_env = {**env, "PR_CHAIN_CONFIG": str(second_config / "config.example.json"),
                         "PR_CHAIN_ENVIRONMENT_ID": "other-fixture", "PR_CHAIN_STATE_DIR": str(root / "other-state")}
            gate = root / "continue"
            command = [str(ROOT / "bin/pr-chain"), "issue", "34", "--build-model", "cmd:fixture-build"]
            first = subprocess.Popen(command, env={**env, "FIXTURE_BARRIER": str(gate)}, cwd=checkout,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                # CI runs these process-heavy scripts in parallel; allow for a busy runner.
                deadline = time.monotonic() + 120
                while not gate.with_suffix(".claimed").exists() and first.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not gate.with_suffix(".claimed").exists():
                    first.kill()
                    self.fail("first controller never reached the post-claim barrier: " + "".join(first.communicate()))
                second = subprocess.run(command, check=False, env=other_env, cwd=second_checkout, capture_output=True, text=True,
                                        timeout=300)
                self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
                self.assertIn("RESULT: CLAIMED", second.stdout)
                self.assertNotIn("isolated worker start", second.stdout)
                self.assertNotIn("[shared_issue_verify] verified", second.stdout)
                self.assertFalse(json.loads(database.read_text())["pulls"])
                gate.touch()
                deadline = time.monotonic() + 120
                checkpoint = None
                while time.monotonic() < deadline and first.poll() is None:
                    record = json.loads(git("--git-dir", bare, "show", "refs/heads/pr-chain-state/issue-34:record.json"))
                    candidate = record.get("checkpoint_oid")
                    accepted = gate.with_suffix(".checkpoint-accepted")
                    if candidate and accepted.exists() and accepted.read_text() == candidate:
                        try:
                            staged = git("--git-dir", bare, "show", candidate + ":staged/tracked.txt")
                            dirty = git("--git-dir", bare, "show", candidate + ":working/tracked.txt")
                            new = git("--git-dir", bare, "show", candidate + ":working/pending.txt")
                        except subprocess.CalledProcessError:
                            pass
                        else:
                            if (staged, dirty, new) == ("staged\n", "working\n", "scratch\n"):
                                checkpoint = candidate
                                break
                    time.sleep(0.15)
                if first.poll() is None:
                    first.kill()
                gate.with_suffix(".disconnect").touch()
                startup, errors = first.communicate(timeout=8)
                first_worker_log = work / "issues" / "34" / "err.txt"
                if first_worker_log.exists():
                    errors += first_worker_log.read_text()[-1000:]
                self.assertIsNotNone(checkpoint, "missing dirty worker checkpoint: " + startup + errors)
            finally:
                gate.with_suffix(".disconnect").touch()
                gate.touch()
                if first.poll() is None:
                    first.kill()
                    first.communicate()
            attempts = []
            restart_command = [sys.executable, str(Path(__file__).resolve()), "observer-at", *command[1:]]
            for elapsed in range(0, 4 * interval + 1, interval):
                try:
                    continued = subprocess.run(
                        restart_command,
                        check=False,
                        env={
                            **other_env,
                            "FIXTURE_OBSERVED_AT": str(10000 + elapsed),
                        },
                        cwd=second_checkout,
                        capture_output=True,
                        text=True,
                        timeout=300,
                    )
                except subprocess.TimeoutExpired as exc:
                    output = "\n".join(
                        value.decode(errors="replace") if isinstance(value, bytes) else value
                        for value in (exc.stdout, exc.stderr)
                        if value
                    )
                    error_file = database.with_suffix(".errors")
                    if error_file.exists():
                        output += "\n" + error_file.read_text()
                    self.fail(f"observer restart timed out after 300 seconds: {output}")
                attempts.append(continued.stdout + continued.stderr)
                if "[shared_release_issue] released" in continued.stdout:
                    break
            state = json.loads(database.read_text())
            errors = database.with_suffix(".errors")
            detail = "\n".join(attempts) + (errors.read_text() if errors.exists() else "")
            if comments := state.get("34/comments", []):
                detail += "\n" + comments[-1]["body"]
            for data in (root / "other-work").glob("issues/34/**/err.txt"):
                detail += data.read_text()[-500:]
            if "[shared_restore] restored" not in detail:
                claim = json.loads(git("--git-dir", bare, "show", "refs/heads/pr-chain-state/issue-34:record.json"))
                detail += f"\nClaim after restart: generation={claim['generation']} pending={claim['pending_effect']}"
                observed = second_checkout / ".git" / "pr-chain-observations.json"
                if observed.exists():
                    detail += "\nObservation: " + observed.read_text()
            self.assertIn("[shared_restore] restored", detail)
            self.assertEqual(len(state["pulls"]), 1, detail)
            pr = state["pulls"][0]
            self.assertTrue(pr["isDraft"])
            self.assertIn("Fixes #34", pr["body"])
            self.assertIn("pr-chain-create:", pr["body"])
            self.assertEqual(git("--git-dir", bare, "show", pr["headRefName"] + ":recovered.txt").strip(), "restored")
            self.assertIn("[shared_release_issue] released", detail)
            self.assertEqual({row["issue_field_id"]: row["value"] for row in state["34/issue-field-values"]}[3], 101)
            self.assertTrue(state["101/comments"])

    def test_registry_outage_and_cli_restart_reset_stale_observation_interval(self):
        from unittest.mock import patch

        sys.path.insert(0, str(ROOT / "chain"))
        from shared_authority import (
            GitPushRefStore,
            ResourceIdentity,
            ResourceKind,
            SharedAuthority,
        )

        with tempfile.TemporaryDirectory(prefix="shared-observer-cli-") as directory:
            root = Path(directory)
            owner_checkout, observer_checkout, bare = root / "owner", root / "observer", root / "origin.git"
            config = root / "config"
            shutil.copytree(TEMPLATE, config)
            gh = root / "gh"
            prefix = shlex.join([sys.executable, str(Path(__file__).resolve())])
            gh.write_text(f'#!/bin/sh\nexec {prefix} gh "$@"\n')
            gh.chmod(0o755)
            database = root / "github.json"
            database.write_text('{"pulls":[]}')
            transport_log = root / "transport.log"
            interval = 15 * 60
            env = {
                "PATH": str(root) + os.pathsep + os.defpath, "HOME": str(root / "home"),
                "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                "GIT_SSH_COMMAND": prefix + " ssh", "GIT_SSH_VARIANT": "ssh", "GIT_ALLOW_PROTOCOL": "file:ssh",
                "PR_CHAIN_CONFIG": str(config / "config.example.json"),
                "PR_CHAIN_STATE_DIR": str(root / "state"), "PR_CHAIN_ENVIRONMENT_ID": "observer-fixture",
                "FIXTURE_GITHUB": str(database), "FIXTURE_BARE": str(bare),
                "FIXTURE_TRANSPORT_LOG": str(transport_log),
            }
            Path(env["HOME"]).mkdir()

            def git(*args):
                return subprocess.check_output(["git", *map(str, args)], env=env, text=True,
                                               stderr=subprocess.PIPE).strip()

            git("init", "--bare", "-b", "main", bare)
            git("clone", bare, owner_checkout)
            (owner_checkout / "README").write_text("fixture base\n")
            git("-C", owner_checkout, "add", "README")
            git("-C", owner_checkout, "commit", "-m", "fixture base")
            git("-C", owner_checkout, "push", "origin", "main")

            with patch.dict(os.environ, env, clear=True):
                owner_authority = SharedAuthority(
                    GitPushRefStore(owner_checkout),
                    heartbeat_interval_seconds=interval,
                    missed_heartbeat_count=3,
                    max_observation_gap_seconds=interval,
                    observer_id="owner-fixture",
                )
                issue_resource = ResourceIdentity(SLUG, ResourceKind.ISSUE, 34)
                owner = owner_authority.acquire(issue_resource, "owner-fixture", "owner-run")

            git("clone", bare, observer_checkout)
            git("-C", observer_checkout, "remote", "set-url", "origin", f"git@github.com:{SLUG}.git")

            def read_config(name):
                return json.loads((config / f"{name}.json").read_text())

            def write_config(name, value):
                (config / f"{name}.json").write_text(json.dumps(value))

            settings = read_config("settings")
            settings["repo"].update(slug=SLUG, checkout=str(observer_checkout), python=sys.executable)
            settings["paths"].update(work=str(root / "work"), lane_root=str(root / "lanes"),
                                     worktree_root=str(root / "worktrees"))
            settings["tools"]["gh"] = str(gh)
            settings["accounts"].update(authors=["fixture"], trusted=["fixture"])
            write_config("settings", settings)

            workflow = read_config("workflow")
            workflow["ownership_verification"]["wait_seconds"] = 10
            workflow["parallel_services"]["heartbeat"].update(
                interval_seconds=interval, missed_before_stale=3
            )
            workflow["nodes"]["start_run"]["settings"]["enabled"] = False
            write_config("workflow", workflow)
            github = read_config("github")
            github.update(claim_field_id=1, worker_field_id=2, pr_field_id=3)
            write_config("github", github)
            environments = read_config("environments")
            environments["records"] = []
            write_config("environments", environments)

            command = [sys.executable, str(Path(__file__).resolve()), "observer-at", "issue", "34"]
            observation_file = observer_checkout / ".git" / "pr-chain-observations.json"
            claim_ref = "refs/heads/pr-chain-state/issue-34"

            def current_claim():
                return json.loads(git("--git-dir", bare, "show", f"{claim_ref}:record.json"))

            def current_observation():
                outer = json.loads(observation_file.read_text())
                scoped = outer.get("default", {}).get("observations", {})
                self.assertEqual(len(scoped), 1, f"expected one persisted issue observation, got {scoped}")
                return next(iter(scoped.values()))

            origin = 10000

            def observer_env(elapsed):
                return {**env, "FIXTURE_OBSERVED_AT": str(origin + elapsed)}

            def select(elapsed):
                result = subprocess.run(command, check=False, env=observer_env(elapsed), cwd=observer_checkout,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(current_claim()["generation"], owner.record.generation)
                return current_observation()

            initial = select(0)
            self.assertEqual(initial["generation"], owner.record.generation)
            self.assertEqual(initial["ready_at_monotonic"], origin + 3 * interval)
            self.assertEqual(select(interval)["observation_token"], initial["observation_token"])

            failed = subprocess.run(command, check=False, env={**observer_env(1.5 * interval), "FIXTURE_OFFLINE": "1"},
                                    cwd=observer_checkout, capture_output=True, text=True, timeout=30)
            self.assertIn("refs/heads/pr-chain-state/environments", failed.stdout + failed.stderr)
            self.assertEqual(transport_log.read_text().splitlines(), ["git-upload-pack fixture/example.git"])
            self.assertEqual(current_claim()["generation"], owner.record.generation)
            self.assertEqual(json.loads(observation_file.read_text())["default"]["observations"], {})

            restarted = select(2 * interval)
            self.assertNotEqual(restarted["observation_token"], initial["observation_token"])
            self.assertEqual(restarted["ready_at_monotonic"], origin + 5 * interval)
            for elapsed in (3 * interval, 4 * interval, 5 * interval - 1):
                self.assertEqual(select(elapsed)["observation_token"], restarted["observation_token"])

            # Each selector uses the real CLI, Git and persisted observations.
            # Only the observer's monotonic clock advances on this timetable.
            takeover = subprocess.Popen(command, env=observer_env(5 * interval), cwd=observer_checkout,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    replacement = current_claim()
                    if replacement["generation"] != owner.record.generation:
                        self.assertEqual(replacement["environment_id"], "observer-fixture")
                        break
                    if takeover.poll() is not None:
                        output, errors = takeover.communicate()
                        self.fail("no takeover after three missed heartbeats: " + output + errors)
                    time.sleep(0.05)
                else:
                    self.fail("no new generation after the fresh 45-minute observation period")
            finally:
                if takeover.poll() is None:
                    takeover.kill()
                takeover.communicate(timeout=10)


if __name__ == "__main__":
    if sys.argv[1:2] in (["ssh"], ["gh"]):
        transport(sys.argv[1:])
    elif sys.argv[1:2] == ["observer-at"]:
        import runpy
        from unittest.mock import patch

        sys.path.insert(0, str(ROOT / "chain"))
        import shared_authority

        class FixtureAuthority(shared_authority.SharedAuthority):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, monotonic=lambda: float(os.environ["FIXTURE_OBSERVED_AT"]), **kwargs)

        sys.argv = [str(ROOT / "bin/pr-chain"), *sys.argv[2:]]
        with patch.object(shared_authority, "SharedAuthority", FixtureAuthority):
            runpy.run_path(sys.argv[0], run_name="__main__")
    else:
        unittest.main()
