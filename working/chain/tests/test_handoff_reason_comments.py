"""pr-chain must record and post scrubbed, deduplicated explanations whenever chain/needs-person or an issue stop is applied."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile


def _load_pr_chain(work_dir: pathlib.Path):
    root = pathlib.Path(__file__).resolve().parents[2]
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_WORK"] = str(work_dir)
    os.environ["PR_CHAIN_WT_ROOT"] = str(work_dir / "wt")
    loader = importlib.machinery.SourceFileLoader("prchain_handoff_test", str(root / "bin/pr-chain"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_handoff_test", loader))
    loader.exec_module(mod)
    mod.WORK = work_dir
    mod.CLAIMS = work_dir / "claims"
    mod.WT_ROOT = work_dir / "wt"
    mod.DRY = False
    mod.cleanup_pr = lambda *a, **k: None
    return mod


def _ok(cmd, stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess(cmd, rc, stdout, stderr)


def main():
    with tempfile.TemporaryDirectory(prefix="pr-chain-handoff-") as raw_tmp:
        work = pathlib.Path(raw_tmp) / "work"
        work.mkdir()
        pc = _load_pr_chain(work)
        calls = []
        fail_add_label = {"flag": False}
        fail_comment = {"flag": False}

        def fake_sh(*cmd, **kwargs):
            calls.append(cmd)
            if cmd[:3] == ("gh", "pr", "edit") and "--add-label" in cmd and fail_add_label["flag"]:
                return _ok(cmd, rc=1, stderr="label edit refused")
            if cmd[:3] in (("gh", "pr", "comment"), ("gh", "issue", "comment")) and fail_comment["flag"]:
                return _ok(cmd, rc=1, stderr="comment failed")
            return _ok(cmd)

        pc.sh = fake_sh
        pc.live_head = lambda pr: "deadbeef1234567890abcdef1234567890abcdef"

        # 1. NEEDS-PERSON directly: adds label, records label_event, posts one scrubbed comment.
        head1 = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
        pc.set_state(10, head=head1, round=2)
        calls.clear()
        pc.die(10, "NEEDS-PERSON", f"a fixer disputed synthetic findings; see {work}/prs/10/r1-fold-red.md")
        st10 = json.loads(pc.state_path(10).read_text(encoding="utf-8"))
        ev10 = st10.get("label_event") or {}
        assert ev10.get("by") == "pr-chain" and ev10.get("to") == "chain/needs-person", st10
        assert ev10.get("from") == "" and ev10.get("status") == "NEEDS-PERSON", ev10
        assert str(work) not in ev10.get("why", ""), "label_event.why must be scrubbed"
        pr_comments = [c for c in calls if c[:3] == ("gh", "pr", "comment")]
        assert len(pr_comments) == 1, calls
        body10 = pr_comments[0][pr_comments[0].index("--body") + 1]
        assert "<!-- pr-chain:needs-person -->" in body10
        assert "pr-chain" in body10 and "chain/needs-person" in body10 and "NEEDS-PERSON" in body10
        assert head1[:12] in body10 and "none" in body10.lower()
        assert str(work) not in body10, "GitHub comment must scrub local work paths"
        assert "disputed synthetic findings" in body10
        windows_path = pc.scrub(r"builder failed at C:\Users\alice\src\private\repo\file.py")
        assert "C:\\Users" not in windows_path and "alice" not in windows_path, windows_path
        windows_space_path = pc.scrub(r"builder failed at C:\Users\alice dir\Private Folder\file.py")
        assert windows_space_path == "builder failed at <local path>", "Windows path with spaces must be fully scrubbed"
        unc_space_path = pc.scrub(r"builder failed at \\server\share dir\Private Folder\file.py")
        assert unc_space_path == "builder failed at <local path>", "UNC path with spaces must be fully scrubbed"

        # POSIX home paths can contain spaces; never expose the path in a public comment,
        # while preserving command arguments and trailing finding text after the path.
        pc.set_state(15, head=head1, round=1)
        calls.clear()
        posix_space_path = "/home/dev user/private repo/file.py"
        pc.die(15, "NEEDS-PERSON", f"builder failed at {posix_space_path}; see exit code 2")
        pr_comments = [c for c in calls if c[:3] == ("gh", "pr", "comment")]
        assert len(pr_comments) == 1, calls
        posix_body = pr_comments[0][pr_comments[0].index("--body") + 1]
        assert "dev user" not in posix_body and "private repo" not in posix_body, posix_body
        assert "see exit code 2" in posix_body, posix_body
        cmd_scrub = pc.scrub("ran /home/dev user/private repo/bin/python -m pytest; found it")
        assert "dev user" not in cmd_scrub and "private repo" not in cmd_scrub, cmd_scrub
        assert "-m pytest; found it" in cmd_scrub, cmd_scrub
        win_cmd_scrub = pc.scrub(r"ran C:\Users\alice dir\Private Folder\python.exe -m pytest; found it")
        assert "alice" not in win_cmd_scrub and "Private Folder" not in win_cmd_scrub, win_cmd_scrub
        assert "-m pytest; found it" in win_cmd_scrub, win_cmd_scrub
        quoted_scrub = pc.scrub('see "/home/dev user/private repo/my file.py" for details')
        assert "dev user" not in quoted_scrub and "my file.py" not in quoted_scrub and "for details" in quoted_scrub, quoted_scrub

        # Deduplication: exact same head + status + why posts no duplicate comment.
        calls.clear()
        pc.die(10, "NEEDS-PERSON", f"a fixer disputed synthetic findings; see {work}/prs/10/r1-fold-red.md")
        assert not [c for c in calls if c[:3] == ("gh", "pr", "comment")], "must deduplicate identical handoff comment"

        # New reason at same head DOES post a fresh explanation.
        calls.clear()
        pc.die(10, "NEEDS-PERSON", "required CI failed only on macOS")
        pr_comments = [c for c in calls if c[:3] == ("gh", "pr", "comment")]
        assert len(pr_comments) == 1 and "macOS" in pr_comments[0][pr_comments[0].index("--body") + 1], pr_comments

        # 2. POLICY-HOLD swapping from chain/resting -> chain/needs-person shows transition.
        head2 = "b2c3d4e5f60718293a4b5c6d7e8f901234567890"
        pc.set_state(11, head=head2, round=1, chain_label="chain/resting")
        calls.clear()
        pc.die(11, "POLICY-HOLD", "fixer said BLOCKED POLICY Only correction requires rewriting commit 73fa86f")
        st11 = json.loads(pc.state_path(11).read_text(encoding="utf-8"))
        assert st11["label_event"]["from"] == "chain/resting" and st11["label_event"]["to"] == "chain/needs-person", st11
        pr_comments = [c for c in calls if c[:3] == ("gh", "pr", "comment")]
        assert len(pr_comments) == 1, calls
        body11 = pr_comments[0][pr_comments[0].index("--body") + 1]
        assert "chain/resting" in body11 and "chain/needs-person" in body11 and "POLICY-HOLD" in body11
        assert "rewriting commit 73fa86f" in body11

        # 3. Retry cap on ERROR: retries 1 & 2 post no needs-person comment; retry RETRY_CAP adds label and posts reason + count.
        head3 = "c3d4e5f60718293a4b5c6d7e8f901234567890ab"
        pc.set_state(12, head=head3, round=1)
        retry_reason = "git worktree add: missing but already registered worktree"
        for attempt in range(1, pc.RETRY_CAP + 1):
            calls.clear()
            pc.die(12, "ERROR", retry_reason)
            pr_comments = [c for c in calls if c[:3] == ("gh", "pr", "comment")]
            if attempt < pc.RETRY_CAP:
                assert not pr_comments, f"attempt {attempt} should not post needs-person comment"
            else:
                assert len(pr_comments) == 1, calls
                body12 = pr_comments[0][pr_comments[0].index("--body") + 1]
                assert f"{pc.RETRY_CAP}/{pc.RETRY_CAP}" in body12 and "ERROR" in body12 and retry_reason in body12

        # 4. Failed label add must not post misleading comment; failed comment must not crash die().
        pc.set_state(13, head=head1, round=1)
        calls.clear()
        fail_add_label["flag"] = True
        pc.die(13, "NEEDS-PERSON", "label write error test")
        fail_add_label["flag"] = False
        assert not [c for c in calls if c[:3] == ("gh", "pr", "comment")], "failed label edit must not post added-label comment"

        pc.set_state(14, head=head1, round=1)
        calls.clear()
        fail_comment["flag"] = True
        assert pc.die(14, "NEEDS-PERSON", "comment failure must stay non-fatal") == "NEEDS-PERSON"
        fail_comment["flag"] = False

        # 5. Issue builder stops (BUILD-FAILED / BLOCKED): records handoff_event and posts scrubbed deduplicated comment.
        pc.issue_set(42, status="building", branch="fix/issue-42-demo", base=head1)
        calls.clear()
        pc.issue_end(42, "BUILD-FAILED", f"leftover worktree {work}/wt/issue-42; clean it")
        ist = json.loads((work / "issues" / "42" / "STATE.json").read_text(encoding="utf-8"))
        hev = ist.get("handoff_event") or {}
        assert hev.get("by") == "pr-chain" and hev.get("from") == "building" and hev.get("to") == "BUILD-FAILED", ist
        assert str(work) not in hev.get("why", ""), "issue handoff_event.why must be scrubbed"
        iss_comments = [c for c in calls if c[:3] == ("gh", "issue", "comment")]
        assert len(iss_comments) == 1, calls
        ibody = iss_comments[0][iss_comments[0].index("--body") + 1]
        assert "<!-- pr-chain:issue-handoff -->" in ibody and "BUILD-FAILED" in ibody and "fix/issue-42-demo" in ibody
        assert str(work) not in ibody, "issue comment must scrub local work paths"

        # Deduplicate repeated identical issue stop; PR-OPENED posts no failure handoff comment.
        calls.clear()
        pc.issue_end(42, "BUILD-FAILED", f"leftover worktree {work}/wt/issue-42; clean it")
        assert not [c for c in calls if c[:3] == ("gh", "issue", "comment")]
        calls.clear()
        pc.issue_end(43, "PR-OPENED", "draft PR #99 at a1b2c3d4", pr=99)
        assert not [c for c in calls if c[:3] == ("gh", "issue", "comment")]

    print("handoff reason comments: PR needs-person/policy-hold/retry-cap/dedup/scrub + issue stops: ok")


if __name__ == "__main__":
    main()
