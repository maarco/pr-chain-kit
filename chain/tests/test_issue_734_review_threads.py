"""Focused regression checks for required review-thread handling in #734."""
import copy
import hashlib
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import types
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = Path(tempfile.mkdtemp(prefix="pr-chain-issue-734-"))
os.environ["TMPDIR"] = str(SCRATCH)
sys.path[:0] = [str(ROOT / "chain"), str(ROOT / "chain/tests")]
fixture_config = importlib.import_module("fixture_config")
shared_landing = importlib.import_module("shared_landing")

os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK=str(SCRATCH / "work"),
    PR_CHAIN_WT_ROOT=str(SCRATCH / "worktrees"),
)
loader = importlib.machinery.SourceFileLoader("prchain_issue_734", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_734", loader))
loader.exec_module(pc)
original_sh = pc.sh
original_land = pc.land
original_reply = getattr(pc, "reply_review_thread", None)
original_resolve = getattr(pc, "resolve_review_thread", None)


def test_classic_branch_protection_gates_landing():
    info = {"baseRefName": "main", "author": {"login": "author"}}
    thread = {
        "id": "PRRT_classic",
        "isResolved": False,
        "path": "src/a.py",
        "line": 1,
        "originalLine": 1,
        "comments": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"body": "Review this line", "author": {"login": "scanner[bot]", "__typename": "Bot"}}],
        },
    }
    landing_calls = []
    pc.pr_info = lambda _pr: info
    pc.ledger = lambda **_kwargs: None
    pc.batch_pr_reason = lambda _pr: False
    pc.current_shared_owner = lambda: None
    shared_landing.worker_context = lambda *_args: "test"

    def api(*args):
        if args[:1] == ("api",) and "/rules/branches/" in args[1]:
            return []
        if args[:1] == ("api",) and args[1].endswith("/branches/main/protection"):
            return {"required_conversation_resolution": {"enabled": True}}
        if args[:2] == ("api", "graphql"):
            return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [thread],
            }}}}}
        raise AssertionError(f"unexpected GitHub call: {args}")

    def sh(*args, **_kwargs):
        landing_calls.append(args)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="landing helper should not run")

    pc.gh_json = api
    pc.sh = sh
    result = pc.land(1, "a" * 40, "reviewer")
    assert result.startswith("LAND-FAILED: unresolved review comment") and not landing_calls, (
        f"classic protection did not gate landing: {result}; helper calls={len(landing_calls)}"
    )
    print("classic conversation resolution gates landing")


def test_plan_unavailable_branch_rules_falls_back_to_classic_protection():
    calls = []

    def api(*args):
        calls.append(args)
        path = args[1]
        if "/rules/branches/" in path:
            raise RuntimeError(
                "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)"
            )
        if path.endswith("/protection"):
            return {"required_conversation_resolution": {"enabled": True}}
        raise AssertionError(args)

    with patch.object(pc, "gh_json", api):
        assert pc.conversation_resolution_required("main") is True
    assert len(calls) == 2 and calls[1][1].endswith("/protection"), calls

    def unauthorized(*_args):
        raise RuntimeError("HTTP 403: Resource not accessible by integration")

    with patch.object(pc, "gh_json", unauthorized):
        try:
            pc.conversation_resolution_required("main")
        except RuntimeError as error:
            assert "Resource not accessible by integration" in str(error)
        else:
            raise AssertionError("an unrelated rules API 403 must remain visible")
    print("plan-unavailable rules API falls back to classic protection")


def test_active_branch_rules_are_paginated():
    first_page = [{"type": "required_status_checks", "parameters": {}} for _ in range(30)]
    second_page = [{"type": "pull_request", "parameters": {"required_review_thread_resolution": True}}]
    calls = []

    def api(*args):
        calls.append(args)
        path = args[1]
        if "/rules/branches/" in path:
            query_page = parse_qs(urlsplit(path).query).get("page", [None])[0]
            page = query_page or next((arg.removeprefix("page=") for arg in args if arg.startswith("page=")), "1")
            return second_page if page == "2" else first_page
        if path.endswith("/protection"):
            return {}
        raise AssertionError(args)

    with patch.object(pc, "gh_json", api):
        assert pc.conversation_resolution_required("main") is True
    rule_calls = [args for args in calls if "/rules/branches/" in args[1]]
    assert len(rule_calls) == 2 and any("page=2" in args[1] or "page=2" in args for args in rule_calls), rule_calls
    assert all(not pc._shared_gh_write(list(args)) for args in rule_calls), rule_calls
    assert pc._shared_gh_write(["api", "repos/example-org/example-repo/issues/1/comments", "-f", "body=reply"])
    print("active branch rules are read across REST pages")


def test_all_bot_comments_are_paginated_before_resolution():
    import chain_steps

    comments = [
        {"id": f"comment-{index}", "body": f"automated note {index}",
         "author": {"login": "scanner[bot]", "__typename": "Bot"}}
        for index in range(101)
    ]
    thread = {
        "id": "PRRT_many",
        "isResolved": False,
        "path": "src/a.py",
        "line": 1,
        "originalLine": 1,
        "comments": {
            "pageInfo": {"hasNextPage": True, "endCursor": "comments-cursor-1"},
            "nodes": comments[:100],
        },
    }
    info = {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main", "files": []}
    resolved = []
    pc.WORK = SCRATCH / "pagination-work"
    pc.CFG.land_mode = "batch"
    pc.DRY = False
    pc.pr_info = lambda _pr: info
    pc.branch_head = lambda _info: "a" * 40
    pc.conversation_resolution_required = lambda _branch: True
    pc.set_state = lambda *_args, **_kwargs: None
    pc.log = lambda _message: None
    pc.land = lambda *_args, **_kwargs: "APPROVED"

    def api(*args):
        assert not pc._shared_gh_write(list(args)), f"review-thread query was treated as a shared write: {args}"
        query = next((arg[6:] for arg in args if arg.startswith("query=")), "")
        if "reviewThreads" in query:
            return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [copy.deepcopy(thread)],
            }}}}}
        return {"data": {"node": {"comments": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": comments[100:],
        }}}}

    def fix(pr, tag, _model, _seed, _head, _last_head):
        report = pc.WORK / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change needed.\nReview thread reply 1: All comments are automated.\nFIXED\n")
        return None, "fixer made no commit"

    pc.gh_json = api
    pc.fix = fix

    def post_reply(_pr, _thread_id, body):
        reply_id = f"chain-reply-{len(comments)}"
        comments.append({"id": reply_id, "body": body,
                         "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"}})
        return reply_id

    pc.reply_review_thread = post_reply
    pc.resolve_review_thread = lambda _pr, thread_id, **_kwargs: resolved.append(thread_id)
    context = types.SimpleNamespace(
        pc=pc,
        pr=1,
        head="a" * 40,
        reviewer="reviewer",
        counts={"land_laps": 0},
        approved=None,
        a=types.SimpleNamespace(fix_model="fix", vision_ok=False),
    )
    outcome = chain_steps.land(context, {})
    assert outcome == "batch_ready" and resolved == ["PRRT_many"], (
        f"bot-only thread was not fully handled: outcome={outcome}, resolved={resolved}"
    )
    print("all bot comments are read before resolving the thread")


def test_human_reply_on_later_thread_during_resolution_stays_open():
    def make_thread(thread_id):
        return {
            "id": thread_id,
            "isResolved": False,
            "path": "src/a.py",
            "line": 1,
            "originalLine": 1,
            "comments": {
                "nodes": [{"body": "bot note", "author": {"login": "scanner[bot]", "__typename": "Bot"}}]
            },
        }

    threads = [make_thread("PRRT_first"), make_thread("PRRT_second")]
    work = Path(tempfile.mkdtemp(prefix="resolution-race-", dir=SCRATCH))
    resolved, replies = [], []

    def snapshot(_pr):
        return [copy.deepcopy(thread) for thread in threads if not thread["isResolved"]]

    def fix(pr, tag, _model, _seed, _head, _last_head):
        report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            "No code change.\nReview thread reply 1: Covered already.\n"
            "Review thread reply 2: Covered already.\nFIXED\n"
        )
        return None, "fixer made no commit"

    def reply(_pr, thread_id, body):
        replies.append(thread_id)
        next(thread for thread in threads if thread["id"] == thread_id)["comments"]["nodes"].append(
            {"id": f"reply-{thread_id}", "body": body, "viewerDidAuthor": True,
             "author": {"login": "maintainer", "__typename": "User"}}
        )
        return f"reply-{thread_id}"

    def resolve(_pr, thread_id, *, expected_snapshot_ids=None, **_kwargs):
        thread = next(thread for thread in threads if thread["id"] == thread_id)
        current_ids = [comment.get("id") for comment in thread["comments"]["nodes"]]
        if expected_snapshot_ids is not None and current_ids != expected_snapshot_ids:
            return False
        thread["isResolved"] = True
        if thread_id == "PRRT_first":
            threads[1]["comments"]["nodes"].append(
                {"body": "Please keep this open.", "author": {"login": "reviewer", "__typename": "User"}}
            )
        resolved.append(thread_id)

    with patch.multiple(
        pc,
        DRY=False,
        WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=snapshot,
        fix=fix,
        reply_review_thread=reply,
        resolve_review_thread=resolve,
    ):
        result = pc.review_thread_gate(1, "fix", "resolution-race")

    assert result["state"] == "needs-person" and resolved == ["PRRT_first"] and "@reviewer" in result["details"], (
        f"later human comment was resolved: result={result}, resolved={resolved}, replies={replies}"
    )
    print("a person joining a later thread during resolution leaves it open")


def test_person_replying_just_before_the_resolve_reopens_the_thread():
    def bot(body):
        return {"id": f"comment-{body}", "body": body,
                "author": {"login": "scanner[bot]", "__typename": "Bot"}}

    def run(person_joins):
        thread = {"id": "PRRT_race", "isResolved": False, "path": "src/a.py", "line": 1, "originalLine": 1,
                  "comments": [bot("bot note")]}
        work, sent = Path(tempfile.mkdtemp(prefix="resolve-race-", dir=SCRATCH)), []

        def api(*args):
            query = next(arg[6:] for arg in args if arg.startswith("query="))
            if "reviewThreads(" in query:
                nodes = [] if thread["isResolved"] else [
                    {**thread, "comments": {"pageInfo": {"hasNextPage": False}, "nodes": list(thread["comments"])}}]
                return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}}
            name = next(name for name in ("unresolveReviewThread", "resolveReviewThread", "addPullRequestReviewThreadReply") if name in query)
            sent.append(name)
            if name == "addPullRequestReviewThreadReply":
                thread["comments"].append({**bot(next(arg[5:] for arg in args if arg.startswith("body="))), "id": "reply",
                                           "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"}})
                return {"data": {name: {"comment": {"id": "reply"}}}}
            if name == "resolveReviewThread" and person_joins:  # after the last look, before GitHub resolves the thread
                thread["comments"].append({"id": "person-reply", "body": "Please keep this open.",
                                            "author": {"login": "reviewer", "__typename": "User"}})
            thread["isResolved"] = name == "resolveReviewThread"
            return {"data": {name: {"thread": {"isResolved": thread["isResolved"], "comments": {
                "totalCount": len(thread["comments"]), "nodes": list(thread["comments"])}}}}}

        def fix(pr, tag, _model, _seed, _head, _last_head):
            report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text("No code change.\nReview thread reply 1: Covered already.\nFIXED\n")
            return None, "fixer made no commit"

        with patch.multiple(
            pc, DRY=False, WORK=work, gh_json=api, fix=fix,
            pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
            branch_head=lambda _info: "a" * 40,
            conversation_resolution_required=lambda _branch: True,
            reply_review_thread=original_reply, resolve_review_thread=original_resolve,
        ):
            return pc.review_thread_gate(1, "fix", "resolve-race"), thread["isResolved"], sent

    result, resolved, sent = run(person_joins=True)
    assert result["state"] == "needs-person" and "@reviewer" in result["details"] and not resolved, (
        f"a thread with a person's reply stayed resolved: result={result}, resolved={resolved}, sent={sent}"
    )
    result, resolved, sent = run(person_joins=False)
    assert result["state"] == "clear" and resolved and "unresolveReviewThread" not in sent, (
        f"a bot-only thread was not left resolved: result={result}, resolved={resolved}, sent={sent}"
    )
    print("a person's reply in the moment of the resolve reopens the thread")


def test_person_reply_hidden_by_newer_bot_comments_stays_open():
    def bot(body):
        return {"id": f"comment-{body}", "body": body,
                "author": {"login": "scanner[bot]", "__typename": "Bot"}}

    person = {"id": "person-reply", "body": "Please keep this open.",
              "author": {"login": "reviewer", "__typename": "User"}}
    thread = {"id": "PRRT_hidden", "isResolved": False, "path": "src/a.py", "line": 1, "originalLine": 1,
              "comments": [bot(f"original bot note {i}") for i in range(101)]}
    work = Path(tempfile.mkdtemp(prefix="hidden-person-", dir=SCRATCH))

    def snapshot(_pr):
        return [copy.deepcopy(thread)] if not thread["isResolved"] else []

    def api(*args):
        query = next(arg[6:] for arg in args if arg.startswith("query="))
        if "addPullRequestReviewThreadReply" in query:
            body = next(arg[5:] for arg in args if arg.startswith("body="))
            thread["comments"].append({"id": "reply", "body": body,
                                       "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"}})
            return {"data": {"addPullRequestReviewThreadReply": {"comment": {"id": "reply"}}}}
        name = "unresolveReviewThread" if "unresolveReviewThread" in query else "resolveReviewThread"
        if name == "resolveReviewThread":
            thread["comments"] = [thread["comments"][-1], person, *[bot(f"new bot {i}") for i in range(100)]]
        thread["isResolved"] = name == "resolveReviewThread"
        comments = thread["comments"][-100:]
        return {"data": {name: {"thread": {"isResolved": thread["isResolved"], "comments": {
            "totalCount": len(thread["comments"]), "nodes": comments}}}}}

    def fix(pr, tag, *_args):
        report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change.\nReview thread reply 1: Already covered.\nFIXED\n")
        return None, "fixer made no commit"

    with patch.multiple(
        pc, DRY=False, WORK=work, pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False},
        branch_head=lambda _info: "a" * 40, conversation_resolution_required=lambda _branch: True,
        review_threads=snapshot, fix=fix, gh_json=api, reply_review_thread=original_reply,
        resolve_review_thread=original_resolve,
    ):
        result = pc.review_thread_gate(1, "fix", "hidden-person")

    assert result["state"] == "needs-person" and "@reviewer" in result["details"] and not thread["isResolved"], (
        f"a human reply hidden behind newer bot comments at an unchanged count was resolved: "
        f"result={result}, resolved={thread['isResolved']}"
    )
    print("a human reply hidden behind newer bot comments stays open")


def test_deleted_line_review_threads_map_to_removing_member():
    with tempfile.TemporaryDirectory(prefix="deleted-review-line-", dir=SCRATCH) as name:
        repo = Path(name)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "probe"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "probe@example.invalid"], cwd=repo, check=True)
        (repo / "src.py").write_text("context\nline-to-delete\ntail\n")
        subprocess.run(["git", "add", "src.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        (repo / "src.py").write_text("context\ntail\n")
        subprocess.run(["git", "commit", "-qam", "delete reviewed line"], cwd=repo, check=True)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        previous_checkout, previous_sh = pc.CHECKOUT, pc.sh
        try:
            pc.CHECKOUT = repo
            pc.sh = original_sh
            member = pc.batch_review_thread_member(
                {"commit": head, "base": base, "heads": {"1": head}},
                {"path": "src.py", "line": None, "originalLine": 2},
            )
        finally:
            pc.CHECKOUT, pc.sh = previous_checkout, previous_sh
        assert member == 1, f"deleted review line should map to member 1, got {member!r}"
    print("deleted review lines map to the member that removed them")


def test_surviving_context_line_maps_to_member_that_edits_nearby_line():
    with tempfile.TemporaryDirectory(prefix="context-review-line-", dir=SCRATCH) as name:
        repo = Path(name)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "probe"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "probe@example.invalid"], cwd=repo, check=True)
        (repo / "src.py").write_text("header\ncontext\nold\nfooter\n")
        subprocess.run(["git", "add", "src.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        (repo / "src.py").write_text("header\ncontext\nnew\nfooter\n")
        subprocess.run(["git", "commit", "-qam", "member edits next line"], cwd=repo, check=True)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        previous_checkout, previous_sh = pc.CHECKOUT, pc.sh
        try:
            pc.CHECKOUT = repo
            pc.sh = original_sh
            mapper = getattr(pc, "batch_review_thread_member", None)
            member = mapper(
                {"commit": head, "base": base, "heads": {"1": head}},
                {"path": "src.py", "line": 2, "originalLine": 2},
            ) if mapper else None
        finally:
            pc.CHECKOUT, pc.sh = previous_checkout, previous_sh
        assert member == 1, f"surviving context line should map to member 1, got {member!r}"


def test_unrelated_base_context_line_is_not_attributed_to_file_editor():
    with tempfile.TemporaryDirectory(prefix="unrelated-context-line-", dir=SCRATCH) as name:
        repo = Path(name)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "probe"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "probe@example.invalid"], cwd=repo, check=True)
        (repo / "src.py").write_text("".join(f"line {n}\n" for n in range(1, 12)))
        subprocess.run(["git", "add", "src.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        (repo / "src.py").write_text("".join(
            "edited member line\n" if n == 10 else f"line {n}\n" for n in range(1, 12)
        ))
        subprocess.run(["git", "commit", "-qam", "member edits distant line"], cwd=repo, check=True)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        previous_checkout, previous_sh = pc.CHECKOUT, pc.sh
        try:
            pc.CHECKOUT = repo
            pc.sh = original_sh
            member = pc.batch_review_thread_member(
                {"commit": head, "base": base, "heads": {"1": head}},
                {"path": "src.py", "line": 2, "originalLine": 2},
            )
        finally:
            pc.CHECKOUT, pc.sh = previous_checkout, previous_sh
        assert member is None, f"unrelated base-owned line was attributed to member {member}"


def test_dry_run_skips_review_thread_processing():
    calls = []
    info = {"state": "OPEN", "isCrossRepository": False, "headRefOid": "a" * 40}
    thread = {"id": "PRRT_dry", "isResolved": False, "path": "src.py", "line": 1,
              "originalLine": 1, "comments": [{"author": {"login": "scanner[bot]", "__typename": "Bot"}}]}
    with tempfile.TemporaryDirectory(dir=SCRATCH) as name:
        work = Path(name) / "work"
        with patch.multiple(
            pc, WORK=work, DRY=True,
            pr_info=lambda _pr: info,
            branch_head=lambda _info: "a" * 40,
            conversation_resolution_required=lambda _branch: calls.append("rules") or True,
            review_threads=lambda _pr: calls.append("threads") or [thread],
            fix=lambda *_args, **_kwargs: calls.append("fix") or (None, "dry run"),
            batch_review_thread_member=lambda *_args: 1,
            batch_end=lambda batch, *_args, **_kwargs: batch,
        ):
            direct = pc.review_thread_gate(1, "fix", "dry")
            batch = pc.batch_review_thread_gate(
                {"pr": 900, "base": "b" * 40, "commit": "c" * 40, "heads": {"1": "a" * 40}},
                {"baseRefName": "main"}, {1: "a" * 40}, {1: {"gate_head": "a" * 40}}, [], [], set(), "fix",
            )
        assert (direct, batch, calls, work.exists()) == ({"state": "clear"}, None, [], False), (
            f"dry thread gates did work: direct={direct}, batch={batch}, calls={calls}, work_exists={work.exists()}"
        )


def test_person_reply_during_approve_only_stays_out_of_batch_ready():
    import chain_steps
    import shared_landing

    threads = []
    work = Path(tempfile.mkdtemp(prefix="approve-thread-race-", dir=SCRATCH))
    info = {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main",
            "author": {"login": "owner"}}
    person = {"id": "person-race", "body": "Please keep this open.",
              "author": {"login": "reviewer", "__typename": "User"}}
    bot_replies, resolved, state_updates = [], [], []

    def helper(*_args, **_kwargs):
        threads.append({"id": "PRRT_approve_race", "isResolved": False, "path": "src.py", "line": 4,
                        "originalLine": 4, "comments": {"nodes": [person]}})
        return types.SimpleNamespace(returncode=0, stdout="approved", stderr="")

    def fix(pr, tag, _model, _seed, _head, _last_head):
        report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change was needed.\nReview thread reply 1: Existing checks cover this.\nFIXED\n")
        return None, "fixer made no commit"

    def reply(_pr, _thread_id, body):
        bot_replies.append(body)
        threads[0]["comments"]["nodes"].append(
            {"id": "chain-reply", "body": body, "viewerDidAuthor": True,
             "author": {"login": "maintainer", "__typename": "User"}}
        )
        return "chain-reply"

    context = types.SimpleNamespace(
        pc=pc, pr=1, head="a" * 40, reviewer="reviewer", counts={"land_laps": 0}, approved=None,
        a=types.SimpleNamespace(fix_model="fix", vision_ok=False),
    )
    with patch.object(pc.CFG, "land_mode", "batch"), \
            patch.object(shared_landing, "worker_context", lambda *_args: "test"), \
            patch.multiple(
                pc, DRY=False, WORK=work, pr_info=lambda _pr: info,
                conversation_resolution_required=lambda _branch: True,
                review_threads=lambda _pr: copy.deepcopy(threads), branch_head=lambda _info: "a" * 40,
                land=original_land, sh=helper, ledger=lambda **_kwargs: None, current_shared_owner=lambda: None,
                batch_pr_reason=lambda _pr: False, fix=fix, reply_review_thread=reply,
                resolve_review_thread=lambda *_args, **_kwargs: resolved.append(True),
                set_state=lambda *_args, **_kwargs: state_updates.append(_kwargs), log=lambda _message: None,
            ):
        outcome = chain_steps.land(context, {})

    assert outcome == "threads_needs_person" and not resolved and bot_replies and not state_updates, (
        f"a person reply during approval did not hold the PR: outcome={outcome}, resolved={resolved}, "
        f"replies={len(bot_replies)}, state_updates={state_updates}"
    )


def test_late_batch_thread_refusal_is_reported_after_helper():
    import shared_landing

    threads = []
    info = {"baseRefName": "main", "author": {"login": "owner"}}
    thread = {"id": "PRRT_batch_race", "isResolved": False, "path": "src.py", "line": 9,
              "originalLine": 9, "comments": {"nodes": [
                  {"body": "Please review this change.",
                   "author": {"login": "reviewer", "__typename": "User"}},
              ]}}

    def helper(*_args, **_kwargs):
        threads.append(thread)
        return types.SimpleNamespace(returncode=1, stdout="STOP: BLOCKED", stderr="")

    with patch.object(shared_landing, "worker_context", lambda *_args: "test"), \
            patch.multiple(
                pc, DRY=False, pr_info=lambda _pr: info,
                conversation_resolution_required=lambda _branch: True,
                review_threads=lambda _pr: copy.deepcopy(threads), land=original_land, sh=helper,
                ledger=lambda **_kwargs: None, current_shared_owner=lambda: None,
                batch_pr_reason=lambda _pr: False,
            ):
        result = pc.land(900, "a" * 40, "reviewer")

    assert all(value in result for value in ("unresolved review comment", "PR #900", "src.py:9", "@reviewer")), result


def test_concurrent_gates_post_only_one_marker_reply():
    thread = {"id": "PRRT_parallel", "isResolved": False, "path": "src.py", "line": 3,
              "originalLine": 3, "comments": {"nodes": [{"id": "bot-1", "body": "review",
              "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    work = Path(tempfile.mkdtemp(prefix="parallel-gate-", dir=SCRATCH))
    report = work / "prs" / "1" / "rparallel-fix" / "fix-report.md"
    report.parent.mkdir(parents=True)
    report.write_text("Review thread reply 1: Addressed in the existing code.\nFIXED\n")
    snapshot_barrier = threading.Barrier(2)
    snapshot_count = threading.local()
    state_lock = threading.Lock()

    def snapshot(_pr):
        count = getattr(snapshot_count, "calls", 0) + 1
        snapshot_count.calls = count
        with state_lock:
            copied = [copy.deepcopy(thread)] if not thread["isResolved"] else []
        if count == 2:
            snapshot_barrier.wait(timeout=5)
        return copied

    def reply(_pr, _thread_id, body):
        with state_lock:
            thread["comments"]["nodes"].append({
                "id": f"reply-{len(thread['comments']['nodes'])}", "body": body,
                "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"},
            })
            reply_id = thread["comments"]["nodes"][-1]["id"]
        return reply_id

    with patch.multiple(
        pc, DRY=False, WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=snapshot,
        fix=lambda *_args: ("b" * 40, "pushed"),
        reply_review_thread=reply,
        resolve_review_thread=lambda *_args, **_kwargs: True,
    ):
        results = []
        callers = [threading.Thread(target=lambda: results.append(pc.review_thread_gate(1, "fix", "parallel")))
                   for _ in range(2)]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(timeout=8)
        assert not any(caller.is_alive() for caller in callers), "parallel gate calls did not finish"

    replies = [comment for comment in thread["comments"]["nodes"] if "<!-- pr-chain-review-thread:" in comment["body"]]
    assert len(replies) == 1, f"expected one idempotent reply, found {len(replies)}; gate states={[r['state'] for r in results]}"


def test_concurrent_gates_with_distinct_work_roots_post_only_one_reply():
    second_loader = importlib.machinery.SourceFileLoader("prchain_issue_734_second", str(ROOT / "bin/pr-chain"))
    second = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_734_second", second_loader))
    second_loader.exec_module(second)
    workers = [pc, second]
    thread = {"id": "PRRT_separate_work", "isResolved": False, "path": "src.py", "line": 3,
              "originalLine": 3, "comments": {"nodes": [{"id": "bot-1", "body": "review",
              "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    state_lock = threading.Lock()
    snapshots = [threading.Barrier(2), threading.Barrier(2), threading.Barrier(2, timeout=0.2)]
    results, errors = [], []

    def configure(module, work):
        local = threading.local()

        def snapshot(_pr):
            local.calls = getattr(local, "calls", 0) + 1
            with state_lock:
                copied = [copy.deepcopy(thread)] if not thread["isResolved"] else []
            if local.calls <= 3:
                try:
                    snapshots[local.calls - 1].wait(timeout=2 if local.calls < 3 else 0.2)
                except threading.BrokenBarrierError:
                    pass
            return copied

        def fix(pr, tag, *_args):
            report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text("No code change.\nReview thread reply 1: Already covered.\nFIXED\n")
            return None, "fixer made no commit"

        def reply(_pr, _thread_id, body):
            with state_lock:
                thread["comments"]["nodes"].append({
                    "id": f"reply-{len(thread['comments']['nodes'])}", "body": body,
                    "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"},
                })
                reply_id = thread["comments"]["nodes"][-1]["id"]
            return reply_id

        module.WORK = work
        module.DRY = False
        module.pr_info = lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"}
        module.branch_head = lambda _info: "a" * 40
        module.conversation_resolution_required = lambda _branch: True
        module.review_threads = snapshot
        module.fix = fix
        module.reply_review_thread = reply
        module.resolve_review_thread = lambda *_args, **_kwargs: True

    for index, worker in enumerate(workers):
        configure(worker, SCRATCH / f"separate-work-{index}")

    def process(worker):
        try:
            results.append(worker.review_thread_gate(1, "fix", "separate-work", required=True))
        except Exception as error:  # noqa: BLE001 - record ordinary worker failures without swallowing interrupts
            errors.append(repr(error))

    callers = [threading.Thread(target=process, args=(worker,)) for worker in workers]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(timeout=5)
    assert not any(caller.is_alive() for caller in callers), "separate-work gates did not finish"
    assert not errors, f"separate-work gate errors: {errors}"
    replies = [comment for comment in thread["comments"]["nodes"]
               if "<!-- pr-chain-review-thread:" in comment["body"]]
    assert len(replies) == 1, f"expected one idempotent reply, found {len(replies)}; gate states={[r['state'] for r in results]}"


def test_reopened_bot_thread_with_new_comment_gets_a_fresh_reply():
    thread_id = "PRRT_reopened_followup"
    old_marker = "<!-- pr-chain-review-thread:" + hashlib.sha256(thread_id.encode()).hexdigest()[:16] + " -->"
    thread = {"id": thread_id, "isResolved": False, "path": "src.py", "line": 3, "originalLine": 3,
              "comments": {"nodes": [
                  {"id": "bot-original", "body": "Original review",
                   "author": {"login": "scanner[bot]", "__typename": "Bot"}},
                  {"id": "chain-old-reply", "body": "Old explanation\n\n" + old_marker,
                   "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"}},
                  {"id": "bot-followup", "body": "New follow-up review",
                   "author": {"login": "scanner[bot]", "__typename": "Bot"}},
              ]}}
    work = SCRATCH / "reopened-followup-work"
    report = work / "prs" / "1" / "rfollowup-fix" / "fix-report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("Review thread reply 1: The new follow-up is covered.\nFIXED\n")
    posted = []

    def resolve(_pr, _thread_id, **_kwargs):
        thread["isResolved"] = True
        return True

    def reply(_pr, _thread_id, body):
        posted.append(body)
        thread["comments"]["nodes"].append({
            "id": "chain-new-reply", "body": body,
            "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"},
        })
        return "chain-new-reply"

    with patch.multiple(
        pc, DRY=False, WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: [copy.deepcopy(thread)] if not thread["isResolved"] else [],
        fix=lambda *_args: (None, "fixer made no commit"),
        reply_review_thread=reply,
        resolve_review_thread=resolve,
    ), patch.object(pc, "review_thread_reply_ids", lambda _thread_id: {"chain-old-reply"}, create=True):
        result = pc.review_thread_gate(1, "fix", "followup")

    assert len(posted) == 1 and "The new follow-up is covered." in posted[0], (
        f"new bot comment got no fresh explanation: replies={len(posted)} state={result['state']}"
    )
    assert result["state"] == "clear" and thread["isResolved"]


def test_bot_comment_arriving_during_reply_is_reprocessed_before_resolve():
    thread = {"id": "PRRT_bot_during_reply", "isResolved": False, "path": "src.py", "line": 3,
              "originalLine": 3, "comments": {"nodes": [{
                  "id": "bot-original", "body": "Original review",
                  "author": {"login": "scanner[bot]", "__typename": "Bot"},
              }]}}
    work = SCRATCH / "bot-during-reply-work"
    report = work / "prs" / "1" / "rbot-reply-fix" / "fix-report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("Review thread reply 1: The original comment is covered.\nFIXED\n")
    posted, resolved = [], []

    def reply(_pr, _thread_id, body):
        posted.append(body)
        thread["comments"]["nodes"].extend([
            {"id": "chain-reply", "body": body, "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"}},
            {"id": "bot-new-followup", "body": "Follow-up arrived during the reply",
             "author": {"login": "scanner[bot]", "__typename": "Bot"}},
        ])
        return "chain-reply"

    def resolve(_pr, thread_id, **_kwargs):
        resolved.append(thread_id)
        thread["isResolved"] = True
        return True

    with patch.multiple(
        pc, DRY=False, WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: [copy.deepcopy(thread)] if not thread["isResolved"] else [],
        fix=lambda *_args: (None, "fixer made no commit"),
        reply_review_thread=reply,
        resolve_review_thread=resolve,
    ):
        result = pc.review_thread_gate(1, "fix", "bot-reply")

    assert len(posted) == 1 and not resolved and result["state"] == "changed" and not thread["isResolved"], (
        f"new bot comment was not reprocessed: replies={len(posted)} resolves={resolved} state={result['state']}"
    )


def test_bot_comment_arriving_before_resolve_snapshot_retries_without_person_hold():
    thread = {"id": "PRRT_bot_before_resolve", "isResolved": False, "path": "src.py", "line": 3,
              "originalLine": 3, "comments": {"nodes": [{
                  "id": "bot-original", "body": "Original review",
                  "author": {"login": "scanner[bot]", "__typename": "Bot"},
              }]}}
    work = SCRATCH / "bot-before-resolve-work"
    report = work / "prs" / "1" / "rbot-resolve-fix" / "fix-report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("Review thread reply 1: The original comment is covered.\nFIXED\n")
    resolved = []

    def reply(_pr, _thread_id, body):
        thread["comments"]["nodes"].append({
            "id": "chain-reply", "body": body,
            "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"},
        })
        return "chain-reply"

    def resolve(_pr, thread_id, **_kwargs):
        thread["comments"]["nodes"].append({
            "id": "bot-new-followup", "body": "Follow-up arrived before resolve",
            "author": {"login": "scanner[bot]", "__typename": "Bot"},
        })
        resolved.append(thread_id)
        return False

    with patch.multiple(
        pc, DRY=False, WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: [copy.deepcopy(thread)] if not thread["isResolved"] else [],
        fix=lambda *_args: (None, "fixer made no commit"),
        reply_review_thread=reply,
        resolve_review_thread=resolve,
    ):
        result = pc.review_thread_gate(1, "fix", "bot-resolve")

    assert resolved == [thread["id"]] and result["state"] == "changed", (
        f"new bot comment during resolve was treated as a person hold: resolves={resolved} state={result['state']}"
    )


def test_human_comment_with_chain_marker_stays_open():
    thread_id = "PRRT_human_marker"
    marker = "<!-- pr-chain-review-thread:" + hashlib.sha256(thread_id.encode()).hexdigest()[:16] + " -->"
    thread = {"id": thread_id, "isResolved": False, "path": "src.py", "line": 3, "originalLine": 3,
              "comments": {"nodes": [{"id": "human", "body": "Please keep this open.\n" + marker,
              "viewerDidAuthor": True, "author": {"login": "maintainer", "__typename": "User"}}]}}
    work = SCRATCH / "human-marker-work"
    report = work / "prs" / "1" / "rhuman-marker-fix" / "fix-report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("Review thread reply 1: This is not my comment.\nFIXED\n")
    resolved, posted = [], []

    def resolve(_pr, _thread_id, **_kwargs):
        thread["isResolved"] = True
        resolved.append(_thread_id)
        return True

    with patch.multiple(
        pc, DRY=False, WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: [copy.deepcopy(thread)] if not thread["isResolved"] else [],
        fix=lambda *_args: (None, "fixer made no commit"),
        reply_review_thread=lambda _pr, _thread_id, body: (
            posted.append(body), thread["comments"]["nodes"].append({
                "id": "chain-reply", "body": body, "viewerDidAuthor": True,
                "author": {"login": "maintainer", "__typename": "User"},
            }), "chain-reply",
        )[-1],
        resolve_review_thread=resolve,
    ):
        result = pc.review_thread_gate(1, "fix", "human-marker")

    assert not resolved and result["state"] == "needs-person" and not thread["isResolved"], (
        f"human review thread was resolved as chain-authored: resolved={resolved}, state={result['state']}"
    )


def test_bot_comment_after_fixer_snapshot_is_not_answered_or_resolved():
    thread = {"id": "PRRT_after_fixer_snapshot", "isResolved": False, "path": "src.py", "line": 3,
              "originalLine": 3, "comments": {"nodes": [{"id": "bot-old", "body": "Old review",
              "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    work = SCRATCH / "after-fixer-snapshot-work"
    report = work / "prs" / "1" / "rafter-fixer-fix" / "fix-report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("Review thread reply 1: The old review is covered.\nFIXED\n")
    posted, resolved = [], []

    def fix(*_args):
        thread["comments"]["nodes"].append({
            "id": "bot-new", "body": "New review arrived after fixer snapshot",
            "author": {"login": "scanner[bot]", "__typename": "Bot"},
        })
        return None, "fixer made no commit"

    def reply(_pr, _thread_id, body):
        posted.append(body)
        thread["comments"]["nodes"].append({
            "id": "chain-reply", "body": body, "viewerDidAuthor": True,
            "author": {"login": "maintainer", "__typename": "User"},
        })
        return "chain-reply"

    def resolve(_pr, thread_id, **_kwargs):
        thread["isResolved"] = True
        resolved.append(thread_id)
        return True

    with patch.multiple(
        pc, DRY=False, WORK=work,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda _info: "a" * 40,
        conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: [copy.deepcopy(thread)] if not thread["isResolved"] else [],
        fix=fix,
        reply_review_thread=reply,
        resolve_review_thread=resolve,
    ):
        result = pc.review_thread_gate(1, "fix", "after-fixer")

    assert not posted and not resolved and result["state"] == "changed" and not thread["isResolved"], (
        f"new bot comment used a stale fixer reply: posted={posted!r}, resolved={resolved}, state={result['state']}"
    )


def test_batch_gate_keeps_threads_from_other_members_in_the_initial_snapshot():
    work = SCRATCH / "multi-member-batch-work"
    threads = [
        {"id": f"PRRT_member_{member}", "isResolved": False, "path": f"f{member}.py", "line": 1,
         "originalLine": 1, "comments": {"nodes": [{
             "id": f"bot_{member}", "body": "Please explain.",
             "author": {"login": "scanner[bot]", "__typename": "Bot"},
         }]}}
        for member in (1, 2)
    ]
    replies, resolved, closed = [], [], []

    def fix(pr, tag, *_args, **_kwargs):
        report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("Review thread reply 1: Already addressed.\nFIXED\n")
        return None, "fixer made no commit"

    def reply(_pr, thread_id, body):
        replies.append(thread_id)
        next(thread for thread in threads if thread["id"] == thread_id)["comments"]["nodes"].append({
            "id": f"reply_{thread_id}", "body": body, "viewerDidAuthor": True,
            "author": {"login": "maintainer", "__typename": "User"},
        })
        return f"reply_{thread_id}"

    def resolve(_pr, thread_id, **_kwargs):
        resolved.append(thread_id)
        next(thread for thread in threads if thread["id"] == thread_id)["isResolved"] = True
        return True

    batch = {"pr": 900, "base": "b" * 40, "commit": "c" * 40,
             "heads": {"1": "1" * 40, "2": "2" * 40}}
    ready = {1: {"gate_head": "1" * 40}, 2: {"gate_head": "2" * 40}}
    live = {1: "1" * 40, 2: "2" * 40}
    rows, chains, skip = [], [], set()

    with patch.multiple(
        pc, DRY=False, WORK=work, conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: copy.deepcopy([thread for thread in threads if not thread["isResolved"]]),
        batch_review_thread_member=lambda _batch, thread: 1 if thread["id"] == "PRRT_member_1" else 2,
        pr_info=lambda _pr: {"state": "OPEN", "isCrossRepository": False},
        branch_head=lambda _info: "a" * 40, review_thread_reply_ids=lambda _thread_id: set(),
        remember_review_thread_reply=lambda *_args: None, fix=fix, reply_review_thread=reply,
        resolve_review_thread=resolve,
        batch_end=lambda batch, _reason, _rows, _red=None: closed.append(batch["pr"]) or dict(batch, pr=None),
    ):
        result = pc.batch_review_thread_gate(
            batch, {"baseRefName": "main"}, live, ready, rows, chains, skip, "fix")

    assert result is None and set(resolved) == {thread["id"] for thread in threads} and not closed, (
        f"known threads on other members were treated as new: result={result!r}, replies={replies}, "
        f"resolved={resolved}, closed={closed}, skip={skip}"
    )
    assert not skip and not chains, f"members were replanned after their existing bot threads were handled: {skip}, {chains}"


def test_late_batch_thread_is_attributed_before_any_member_is_replanned():
    work = SCRATCH / "late-batch-member-work"
    threads = [
        {"id": f"PRRT_late_member_{member}", "isResolved": False, "path": f"f{member}.py", "line": 1,
         "originalLine": 1, "comments": {"nodes": [{"id": f"bot_{member}", "body": "Please explain.",
         "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
        for member in (1, 2)
    ]
    late = {"id": "PRRT_late_member_3", "isResolved": False, "path": "f2.py", "line": 2,
            "originalLine": 2, "comments": {"nodes": [{"id": "bot_3", "body": "One more question.",
            "author": {"login": "scanner[bot]", "__typename": "Bot"}}]}}
    replies, resolved, closed = [], [], []
    known_reply_ids = {}
    added = False

    def fix(pr, tag, *_args, **_kwargs):
        nonlocal added
        report = work / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            "Review thread reply 1: Already addressed.\n"
            "Review thread reply 2: Already addressed.\nFIXED\n"
        )
        if pr == 1 and not added:
            threads.append(copy.deepcopy(late))
            added = True
        return None, "fixer made no commit"

    def reply(pr, thread_id, body):
        reply_id = f"reply_{thread_id}"
        replies.append(thread_id)
        next(thread for thread in threads if thread["id"] == thread_id)["comments"]["nodes"].append({
            "id": reply_id, "body": body, "viewerDidAuthor": True,
            "author": {"login": "maintainer", "__typename": "User"},
        })
        return reply_id

    def remember(thread_id, reply_id):
        known_reply_ids.setdefault(thread_id, set()).add(reply_id)

    def resolve(_pr, thread_id, **_kwargs):
        resolved.append(thread_id)
        next(thread for thread in threads if thread["id"] == thread_id)["isResolved"] = True
        return True

    batch = {"pr": 900, "base": "b" * 40, "commit": "c" * 40,
             "heads": {"1": "1" * 40, "2": "2" * 40}}
    ready = {1: {"gate_head": "1" * 40}, 2: {"gate_head": "2" * 40}}
    live = {1: "1" * 40, 2: "2" * 40}
    rows, chains, skip = [], [], set()

    with patch.multiple(
        pc, DRY=False, WORK=work, conversation_resolution_required=lambda _branch: True,
        review_threads=lambda _pr: copy.deepcopy([thread for thread in threads if not thread["isResolved"]]),
        batch_review_thread_member=lambda _batch, thread: 1 if thread["id"].endswith("_1") else 2,
        pr_info=lambda pr: {"number": pr, "state": "OPEN", "isCrossRepository": False, "baseRefName": "main"},
        branch_head=lambda info: "1" * 40 if info["number"] == 1 else "2" * 40,
        review_thread_reply_ids=lambda thread_id: known_reply_ids.get(thread_id, set()),
        remember_review_thread_reply=remember, fix=fix, reply_review_thread=reply, resolve_review_thread=resolve,
        batch_end=lambda batch, _reason, _rows, _red=None: closed.append(batch["pr"]) or dict(batch, pr=None),
    ):
        result = pc.batch_review_thread_gate(
            batch, {"baseRefName": "main"}, live, ready, rows, chains, skip, "fix"
        )

    expected = {thread["id"] for thread in (threads[0], threads[1], late)}
    assert result is None and set(resolved) == expected and not closed and not skip and not chains, (
        f"the late member-2 thread caused unrelated member replanning: result={result!r}, "
        f"replies={replies}, resolved={resolved}, closed={closed}, skip={skip}, chains={chains}"
    )


def test_generic_batch_landing_refusal_rechecks_threads_before_striking_members():
    base, commit = "b" * 40, "c" * 40
    batch = {"pr": 900, "base": base, "commit": commit, "branch": "merge-flow/batch-900",
             "heads": {"1": "1" * 40, "2": "2" * 40}, "opened": "2026-01-01T00:00:00Z"}
    ready = {1: {"gate_head": "1" * 40}, 2: {"gate_head": "2" * 40}}
    live = {1: "1" * 40, 2: "2" * 40}
    view = {"state": "OPEN", "isDraft": False, "headRefOid": commit, "baseRefName": pc.CFG.branch,
            "statusCheckRollup": []}
    gate_calls, ended = [], []

    def api(*args):
        if args[:2] == ("pr", "view"):
            return view if args[2] == "900" else {"statusCheckRollup": []}
        raise AssertionError(f"unexpected GitHub call: {args}")

    def shell(*args, **_kwargs):
        output = f"{base}\n" if "rev-parse" in args else ""
        return types.SimpleNamespace(returncode=0, stdout=output, stderr="")

    def thread_gate(*_args, **_kwargs):
        gate_calls.append(True)
        return None if len(gate_calls) == 1 else (batch, False)

    def close(batch_to_close, *_args):
        ended.append(batch_to_close["pr"])
        return batch_to_close

    with patch.object(pc.kit, "check_results", lambda _rollup: {check: "SUCCESS" for check in pc.kit.CHECKS}), \
            patch.object(pc.merge_flow, "verify", lambda *_args: []), \
            patch.multiple(
                pc, DRY=False, gh_json=api, sh=shell, batch_review_thread_gate=thread_gate,
                gh_client=lambda: types.SimpleNamespace(prs=lambda **_kwargs: []),
                land=lambda *_args, **_kwargs: "LAND-FAILED: STOP: BLOCKED", batch_end=close,
                batch_strikes=lambda *_args, **_kwargs: {"strikes": []}, batch_save=lambda *_args: None,
                ledger=lambda **_kwargs: None,
                BATCH_LAND_TRIES=1,
            ):
        result = pc.batch_open_step(batch, live, ready, [], [], set(), skip=set(), fix_model="fix")

    assert gate_calls == [True, True] and result == (batch, False) and not ended, (
        f"generic merge refusal skipped the thread recheck and could strike every member: "
        f"gate_calls={gate_calls}, result={result!r}, ended={ended}"
    )


if __name__ == "__main__":
    test_plan_unavailable_branch_rules_falls_back_to_classic_protection()
    test_active_branch_rules_are_paginated()
    test_classic_branch_protection_gates_landing()
    test_all_bot_comments_are_paginated_before_resolution()
    test_human_reply_on_later_thread_during_resolution_stays_open()
    test_person_replying_just_before_the_resolve_reopens_the_thread()
    test_person_reply_hidden_by_newer_bot_comments_stays_open()
    test_deleted_line_review_threads_map_to_removing_member()
    test_surviving_context_line_maps_to_member_that_edits_nearby_line()
    test_unrelated_base_context_line_is_not_attributed_to_file_editor()
    test_dry_run_skips_review_thread_processing()
    test_person_reply_during_approve_only_stays_out_of_batch_ready()
    test_late_batch_thread_refusal_is_reported_after_helper()
    test_concurrent_gates_post_only_one_marker_reply()
    test_concurrent_gates_with_distinct_work_roots_post_only_one_reply()
    test_reopened_bot_thread_with_new_comment_gets_a_fresh_reply()
    test_bot_comment_arriving_during_reply_is_reprocessed_before_resolve()
    test_bot_comment_arriving_before_resolve_snapshot_retries_without_person_hold()
    test_human_comment_with_chain_marker_stays_open()
    test_bot_comment_after_fixer_snapshot_is_not_answered_or_resolved()
    test_batch_gate_keeps_threads_from_other_members_in_the_initial_snapshot()
    test_late_batch_thread_is_attributed_before_any_member_is_replanned()
    test_generic_batch_landing_refusal_rechecks_threads_before_striking_members()
