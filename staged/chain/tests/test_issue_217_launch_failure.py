"""Launch failures remain retryable and repeated failures are visible to operators."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue217-") as tmp:
    root = Path(tmp)
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_PYTHON"] = sys.executable
    os.environ["KIT_WORK"] = str(root / "work")
    os.environ["PR_CHAIN_WT_ROOT"] = str(root / "wt")
    loader = importlib.machinery.SourceFileLoader("pc217", str(ROOT / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc217", loader))
    loader.exec_module(pc)
    __import__("gh_legacy").legacy(pc)  # its gh_json stubs answer the GitHub client too (#353)
    pc.WORK.mkdir(parents=True)
    pc.WT_ROOT.mkdir()
    checkout = root / "checkout"
    checkout.mkdir()

    def git(*args, cwd=checkout):
        return subprocess.run(("git", *args), cwd=cwd, check=True, capture_output=True, text=True)

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (checkout / "README").write_text("base\n")
    git("add", "README")
    git("commit", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", git("rev-parse", "HEAD").stdout.strip())
    pc.CHECKOUT = checkout
    pc.preflight_issue = lambda *_args, **_kw: "build"
    pc.release = lambda key: None
    pc.install_hook = lambda *args: None
    real_sh = pc.sh

    def fake_sh(*cmd, **kwargs):
        if cmd[0] == "gh" or (cmd[0] == "git" and ("fetch" in cmd or "ls-remote" in cmd)):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0] == "/bin/ps":  # the host's process list is not this test's input (#529)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_sh(*cmd, **kwargs)

    pc.sh = fake_sh
    # Another run of this test on the same host (two CI runners on one machine) shows up in /bin/ps with
    # issue-217 in its command line. This test must not depend on what else runs on the host (#529).
    neighbour = subprocess.Popen(["sh", "-c", "sleep 120", "issue-217-neighbour"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    atexit.register(neighbour.kill)  # a failed assertion below must not leave it running for later tests
    issue = {"number": 217, "title": "broken launch", "body": "", "state": "OPEN",
             "labels": [{"name": "bug"}], "assignees": []}
    pc.gh_json = lambda *args: ([] if args[:2] == ("pr", "list") else
                                [issue] if args[:2] == ("issue", "list") else issue)

    def failed_agent(role, model, brief, cwd, outdir, key):
        result = subprocess.run([sys.executable, "-c", "import sys; print('ERROR: bad model', file=sys.stderr); sys.exit(1)"],
                                capture_output=True, text=True, check=False)
        (outdir / "err.txt").write_text(result.stderr)
        (outdir / "out.jsonl").write_text("")
        return {"rc": result.returncode, "secs": 1}

    pc.run_agent = failed_agent
    # build_issue builds only under a verified issue owner for this issue number
    pc.set_shared_owner(types.SimpleNamespace(
        kind="issue", number=217, supervisor=None, generation=217,
        snapshot=types.SimpleNamespace(record=types.SimpleNamespace(
            owned_branch_ref="refs/heads/fix/issue-217-broken-launch"))))
    status = pc.build_issue(217, type("Args", (), {"build_model": "stub"})())
    assert status == "BUILD-ERROR", f"launch failure ended as {status}"
    assert "already tried" not in (pc.issue_owner_reason(issue, {}, "") or "")
    state_path = pc.WORK / "issues/217/STATE.json"
    state = json.loads(state_path.read_text())
    state["retry_at"] = time.time() - 1
    state_path.write_text(json.dumps(state))
    assert pc.pick_issue() == 217
    neighbour.kill()
    neighbour.wait()

    # Historical failed builds are migrated only with matching short-run evidence.
    historical = {**issue, "number": 218}
    old_dir = pc.issue_dir(218)
    (old_dir / "STATE.json").write_text(json.dumps({"status": "BUILD-FAILED", "why": "builder said: NO-REPORT"}))
    (old_dir / "err.txt").write_text("ERROR: old model\n")
    rows = [{"stage": "agent", "role": "build", "pr": "i218", "secs": 4, "rc": 1},
            {"stage": "issue-end", "issue": 218, "status": "BUILD-FAILED", "why": "builder said: NO-REPORT"}]
    pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert pc.issue_owner_reason(historical, {}, "") is None
    assert json.loads((old_dir / "STATE.json").read_text())["status"] == "BUILD-ERROR"
    rows[0]["secs"] = 90
    pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
    (old_dir / "STATE.json").write_text(json.dumps({"status": "BUILD-FAILED", "why": "builder said: NO-REPORT"}))
    assert "already tried" in pc.issue_owner_reason(historical, {}, "")

    # Three consecutive short no-report runs cause one page until recovery.
    rows = []
    for n in (218, 219, 220):
        d = pc.issue_dir(n)
        (d / "err.txt").write_text("startup banner\nERROR: bad model\n")
        rows.extend([{"stage": "agent", "role": "build", "pr": f"i{n}", "secs": 4, "rc": 1},
                     {"stage": "issue-end", "issue": n, "status": "BUILD-FAILED", "why": "builder said: NO-REPORT"}])
    pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
    pages = []
    pc.CFG.notify_cmd = "page-test"
    def page_sh(*cmd, **kwargs):
        if cmd[0] == "page-test":
            pages.append(cmd[1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return fake_sh(*cmd, **kwargs)
    pc.sh = page_sh
    pc.loop_alive = lambda: True
    pc.run_janitor = lambda: None
    pc.system_temp_warning = lambda: None
    pc.gh_json = lambda *args: []
    found = pc.doctor()
    assert any(row["kind"] == "build-broken" for row in found)
    assert len(pages) == 1 and "ERROR: bad model" in pages[0]
    pc.doctor()
    assert len(pages) == 1

    # A failed notification must stay visible and retry until one succeeds.
    pc.DOCTOR.unlink()
    pages.clear()
    notify_rc = 1

    def page_sh(*cmd, **kwargs):
        if cmd[0] == "page-test":
            pages.append(cmd[1])
            return subprocess.CompletedProcess(cmd, notify_rc, "", "")
        return fake_sh(*cmd, **kwargs)

    pc.sh = page_sh
    failed_notice = pc.doctor()
    assert len(pages) == 1 and "ERROR: bad model" in pages[0]
    assert any(row["action"] == "notification failed; will retry" for row in failed_notice)
    assert json.loads(pc.DOCTOR.read_text()).get("paged_build_broken") is None
    failed_notice = pc.doctor()
    assert len(pages) == 2
    assert any(row["action"] == "notification failed; will retry" for row in failed_notice)
    notify_rc = 0
    pc.doctor()
    assert len(pages) == 3
    pc.doctor()
    assert len(pages) == 3
print("PASS")
