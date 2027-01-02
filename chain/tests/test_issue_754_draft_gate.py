"""A repository's gate may check for drafts: the land step marks a pull request ready, so it is no finding before the review (#754)."""
import fixture_config  # noqa: F401,I001  (first: it points the kit at a throwaway configuration)

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from test_review_gate_routing import run_probe

DRAFT = "draft_state: pull request is still a draft"
ISSUE = "linked_issue: no 'Fixes #N' or 'Refs #N' in the pull request body"

GATE = """
gate = {gate!r}
module.sh = lambda *a, **k: types.SimpleNamespace(returncode=1 if "--pr" in a else 0, stdout=gate if "--pr" in a else "", stderr="")
found = module.gate_findings(7)
assert found == {found!r}, found
"""
CHECK = """
module.check_summary = lambda _url: {items!r}
red = dict(name="dod/ready-for-review", conclusion="FAILURE", detailsUrl="")
assert module.later_owned(red) is {later!r}
"""


def probe(code):
    with tempfile.TemporaryDirectory() as tmp:
        run_probe(Path(tmp), code)


def test_a_draft_alone_is_no_finding_before_the_review():
    probe(GATE.format(gate=f"- {DRAFT}\nAudited 7\n", found=[]))


def test_another_failure_beside_the_draft_is_still_a_finding():
    probe(GATE.format(gate=f"- {DRAFT}\n- {ISSUE}\nAudited 7\n", found=[ISSUE]))


def test_a_red_check_with_only_the_draft_waits_for_the_land_step():
    probe(CHECK.format(items=[f"- {DRAFT}"], later=True))


def test_a_red_check_with_more_than_the_draft_does_not_wait():
    probe(CHECK.format(items=[f"- {DRAFT}", f"- {ISSUE}"], later=False))


def land_with_required_draft_dod(
    tmp_path, after, approve_only=False, fresh_dod_failure=False, fresh_dod_pending=False, pause_seconds=0,
    fresh_dod_offset=None, stale_dod_offset=None, pre_ready_failure_then_pass=False,
    pre_ready_failure_persists=False, ready_offset=-5,
    prior_ready_event=False, ready_event_delayed=False, pre_ready_dod_equal_ready_timestamp=False,
    pass_dod_offset=None, second_ready_event=False, second_ready_during_dod_read=False,
    no_required_dod=False, no_dod_run=False,
):
    tmp_path = Path(tempfile.mkdtemp(prefix="land-", dir=tmp_path))
    root = Path(__file__).resolve().parents[2]
    head = "a" * 40
    clock_start = time.time()
    fresh_dod_at = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock_start + (fresh_dod_offset if fresh_dod_offset is not None else 0))
    )
    pre_ready_dod_offset = ready_offset if pre_ready_dod_equal_ready_timestamp else ready_offset - 5
    pre_ready_dod_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock_start + pre_ready_dod_offset))
    post_ready_dod_at = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ",
        time.gmtime(clock_start + (pass_dod_offset if pass_dod_offset is not None else ready_offset + 5)),
    )
    ready_event_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock_start + ready_offset))
    second_ready_event_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock_start + ready_offset + 10))
    prior_ready_event_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock_start + ready_offset - 20))
    stale_dod_at = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock_start + (stale_dod_offset if stale_dod_offset is not None else -10))
    )
    before = {"state": "OPEN", "isDraft": True, "author": {"login": "owner"}, "headRefOid": head,
              "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
              "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "FAILURE",
                                      "detailsUrl": "https://example.test/runs/1"}], "mergedBy": None, "mergeCommit": None}
    fake = tmp_path / "gh"
    fake.write_text(
        "#!/bin/sh\n"
        "case \"$1 $2\" in\n"
        "  'pr ready') : > \"$PROBE_READY\"; exit 0 ;;\n"
        "  'pr merge') : > \"$PROBE_MERGE\"; exit 0 ;;\n"
        "  'pr view') if [ -f \"$PROBE_MERGE\" ]; then printf '%s\\n' \"$PROBE_MERGED_STATE\"; "
        "elif [ -f \"$PROBE_READY\" ]; then printf '%s\\n' '" + json.dumps(after) + "'; "
        "else printf '%s\\n' '" + json.dumps(before) + "'; fi; exit 0 ;;\n"
        "esac\n"
        "if [ \"$1\" = api ]; then case \"$2\" in\n"
        "  *check-runs*) if [ \"$PROBE_NO_DOD_RUN\" = 1 ]; then printf '{\"check_runs\":[]}\\n'; exit 0; fi; "
        "calls=0; if [ -f \"$PROBE_DOD_CALLS\" ]; then calls=$(cat \"$PROBE_DOD_CALLS\"); fi; "
        "calls=$((calls + 1)); printf '%s' \"$calls\" > \"$PROBE_DOD_CALLS\"; "
        "if [ -f \"$PROBE_READY\" ] && [ \"$PROBE_SECOND_READY_DURING_DOD_READ\" = 1 ]; then "
        "timeline_calls=0; if [ -f \"$PROBE_TIMELINE_CALLS\" ]; then timeline_calls=$(cat \"$PROBE_TIMELINE_CALLS\"); fi; "
        "timeline_calls=$((timeline_calls + 1)); printf '%s' \"$timeline_calls\" > \"$PROBE_TIMELINE_CALLS\"; "
        "printf '{\"check_runs\":[{\"id\":3,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"success\",\"output\":{\"summary\":\"pass before newer ready event\"}}]}\\n' \"$PROBE_POST_READY_DOD_AT\" \"$PROBE_POST_READY_DOD_AT\"; "
        "elif [ -f \"$PROBE_READY\" ] && [ \"$PROBE_PRE_READY_FAILURE_PERSISTS\" = 1 ]; then "
        "printf '{\"check_runs\":[{\"id\":2,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"between snapshot and ready\"}},{\"id\":1,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"stale failure\"}}]}\\n' \"$PROBE_PRE_READY_DOD_AT\" \"$PROBE_PRE_READY_DOD_AT\" \"$PROBE_STALE_DOD_COMPLETED_AT\" \"$PROBE_STALE_DOD_COMPLETED_AT\"; "
        "elif [ -f \"$PROBE_READY\" ] && [ \"$PROBE_PRE_READY_THEN_PASS\" = 1 ] && [ \"$calls\" -eq 2 ]; then "
        "printf '{\"check_runs\":[{\"id\":2,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"between snapshot and ready\"}},{\"id\":1,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"stale failure\"}}]}\\n' \"$PROBE_PRE_READY_DOD_AT\" \"$PROBE_PRE_READY_DOD_AT\" \"$PROBE_STALE_DOD_COMPLETED_AT\" \"$PROBE_STALE_DOD_COMPLETED_AT\"; "
        "elif [ -f \"$PROBE_READY\" ] && [ \"$PROBE_PRE_READY_THEN_PASS\" = 1 ]; then "
        "printf '{\"check_runs\":[{\"id\":3,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"success\",\"output\":{\"summary\":\"fresh pass\"}},{\"id\":2,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"between snapshot and ready\"}}]}\\n' \"$PROBE_POST_READY_DOD_AT\" \"$PROBE_POST_READY_DOD_AT\" \"$PROBE_PRE_READY_DOD_AT\" \"$PROBE_PRE_READY_DOD_AT\"; "
        "elif [ -f \"$PROBE_READY\" ] && [ \"$PROBE_FRESH_DOD_PENDING\" = 1 ]; then "
        "now=${PROBE_DOD_COMPLETED_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}; "
        "printf '{\"check_runs\":[{\"id\":2,\"started_at\":\"%s\",\"status\":\"in_progress\",\"output\":{\"summary\":\"fresh pending\"}}]}\\n' \"$now\"; "
        "elif [ -f \"$PROBE_READY\" ] && [ \"$PROBE_FRESH_DOD_FAILURE\" = 1 ]; then "
        "now=${PROBE_DOD_COMPLETED_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}; "
        "printf '{\"check_runs\":[{\"id\":2,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"fresh failure\"}},{\"id\":1,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"stale failure\"}}]}\\n' \"$now\" \"$now\" \"$PROBE_STALE_DOD_COMPLETED_AT\" \"$PROBE_STALE_DOD_COMPLETED_AT\"; "
        "else printf '{\"check_runs\":[{\"id\":1,\"started_at\":\"%s\",\"completed_at\":\"%s\",\"conclusion\":\"failure\",\"output\":{\"summary\":\"stale failure\"}}]}\\n' \"$PROBE_STALE_DOD_COMPLETED_AT\" \"$PROBE_STALE_DOD_COMPLETED_AT\"; fi; exit 0 ;;\n"
        "  repos/example/repo/issues/1/timeline?per_page=100) calls=0; "
        "if [ -f \"$PROBE_TIMELINE_CALLS\" ]; then calls=$(cat \"$PROBE_TIMELINE_CALLS\"); fi; "
        "calls=$((calls + 1)); printf '%s' \"$calls\" > \"$PROBE_TIMELINE_CALLS\"; "
        "if [ -f \"$PROBE_READY\" ]; then "
        "if [ \"$PROBE_SECOND_READY_DURING_DOD_READ\" = 1 ] && [ \"$calls\" -ge 4 ]; then printf '3 %s\\n' \"$PROBE_SECOND_READY_EVENT_AT\"; "
        "elif [ \"$PROBE_SECOND_READY_EVENT\" = 1 ] && [ \"$calls\" -ge 3 ]; then printf '3 %s\\n' \"$PROBE_SECOND_READY_EVENT_AT\"; "
        "elif [ \"$PROBE_READY_EVENT_DELAYED\" = 1 ] && [ \"$calls\" -eq 2 ]; then printf '1 %s\\n' \"$PROBE_PRIOR_READY_EVENT_AT\"; "
        "else printf '2 %s\\n' \"$PROBE_READY_EVENT_AT\"; fi; "
        "elif [ \"$PROBE_PRIOR_READY_EVENT\" = 1 ]; then printf '1 %s\\n' \"$PROBE_PRIOR_READY_EVENT_AT\"; fi ;;\n"
        "  repos/example/repo/rules/branches/main) if [ \"$PROBE_NO_REQUIRED_DOD\" = 1 ]; then printf '%s\\n' '[]'; "
        "else printf '%s\\n' '[{\"type\":\"required_status_checks\",\"parameters\":{\"required_status_checks\":[{\"context\":\"dod/ready-for-review\"}]}}]'; fi ;;\n"
        "  repos/example/repo/branches/main/protection/required_status_checks) printf '%s\\n' '{\"contexts\":[],\"checks\":[]}' ;;\n"
        "  *) printf '{}\\n' ;; esac; exit 0; fi\n"
        "exit 0\n"
    )
    fake.chmod(0o755)
    env = os.environ.copy() | {
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "KIT_REPO": "example/repo",
        "KIT_MERGER": "bot",
        "KIT_WORK": str(tmp_path / "work"),
        "PROBE_READY": str(tmp_path / "ready"),
        "PROBE_MERGE": str(tmp_path / "merge-attempted"),
        "PROBE_MERGED_STATE": json.dumps(dict(after, state="MERGED", isDraft=False, mergedBy={"login": "bot"},
                                               mergeCommit={"oid": "c" * 40})),
        "PROBE_FRESH_DOD_FAILURE": "1" if fresh_dod_failure else "0",
        "PROBE_FRESH_DOD_PENDING": "1" if fresh_dod_pending else "0",
        "PROBE_PRE_READY_THEN_PASS": "1" if pre_ready_failure_then_pass else "0",
        "PROBE_PRE_READY_FAILURE_PERSISTS": "1" if pre_ready_failure_persists else "0",
        "PROBE_PRIOR_READY_EVENT": "1" if prior_ready_event else "0",
        "PROBE_READY_EVENT_DELAYED": "1" if ready_event_delayed else "0",
        "PROBE_SECOND_READY_EVENT": "1" if second_ready_event else "0",
        "PROBE_SECOND_READY_DURING_DOD_READ": "1" if second_ready_during_dod_read else "0",
        "PROBE_TIMELINE_CALLS": str(tmp_path / "timeline-calls"),
        "PROBE_DOD_CALLS": str(tmp_path / "dod-calls"),
        "PROBE_DOD_COMPLETED_AT": fresh_dod_at,
        "PROBE_STALE_DOD_COMPLETED_AT": stale_dod_at,
        "PROBE_PRE_READY_DOD_AT": pre_ready_dod_at,
        "PROBE_POST_READY_DOD_AT": post_ready_dod_at,
        "PROBE_NO_REQUIRED_DOD": "1" if no_required_dod else "0",
        "PROBE_NO_DOD_RUN": "1" if no_dod_run else "0",
        "PROBE_PRIOR_READY_EVENT_AT": prior_ready_event_at,
        "PROBE_READY_EVENT_AT": ready_event_at,
        "PROBE_SECOND_READY_EVENT_AT": second_ready_event_at,
        "PROBE_CLOCK_START": str(clock_start),
        "LAND_PAUSE": str(pause_seconds),
    }
    env.pop("PR_CHAIN_CONFIG", None)
    env.pop("PR_CHAIN_LANDING_OWNERS", None)
    (tmp_path / "work").mkdir()
    clock_shim = """
import os, runpy, sys, time
land = os.path.realpath(sys.argv[1])
now = [float(os.environ["PROBE_CLOCK_START"])]
real_sleep = time.sleep
def fake_time():
    return now[0]
def fake_sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) == land:
        now[0] += seconds
    else:
        real_sleep(seconds)
time.time = fake_time
time.sleep = fake_sleep
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", clock_shim, str(root / "agent-kit/land/land_pr.py"), "1", head, "bot", head, "review",
         *( ["--approve-only"] if approve_only else [])],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, tmp_path / "ready"


def test_land_marks_a_draft_ready_before_requiring_its_dod_check(tmp_path):
    head = "a" * 40
    after = {"state": "MERGED", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS",
                                     "detailsUrl": "https://example.test/runs/2"}],
             "mergedBy": {"login": "bot"}, "mergeCommit": {"oid": "c" * 40}}
    result, ready = land_with_required_draft_dod(tmp_path, after)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ready.exists()


def test_approve_only_waits_when_the_only_dod_result_is_pre_ready(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "FAILURE",
                                     "detailsUrl": "https://example.test/runs/1"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(
        tmp_path, after, approve_only=True, stale_dod_offset=-2, ready_offset=0
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert ready.exists()
    assert "dod/ready-for-review still red and not re-run since ready" in result.stdout + result.stderr


def test_approve_only_with_no_required_dod_run_does_not_wait(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(
        tmp_path, after, approve_only=True, no_required_dod=True, no_dod_run=True,
    )
    assert ready.exists()
    assert result.returncode == 0, result.stdout + result.stderr


def test_approve_only_stops_on_a_fresh_failed_dod_result_after_ready(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "UNSTABLE", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "FAILURE",
                                     "detailsUrl": "https://example.test/runs/2"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(tmp_path, after, approve_only=True, fresh_dod_failure=True)
    assert ready.exists()
    assert result.returncode != 0, result.stdout + result.stderr
    assert "dod/ready-for-review failed after ready" in result.stdout + result.stderr


def test_landing_paths_stop_on_failure_after_ready(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [], "mergedBy": None, "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, fresh_dod_failure=True, fresh_dod_offset=1, ready_offset=0
        )
        assert ready.exists()
        assert result.returncode != 0, result.stdout + result.stderr
        assert "dod/ready-for-review failed after ready" in result.stdout + result.stderr


def test_approve_only_waits_for_pass_after_a_failure_started_before_ready(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS",
                                     "detailsUrl": "https://example.test/runs/3"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(
        tmp_path, after, approve_only=True, pre_ready_failure_then_pass=True, ready_offset=10
    )
    assert ready.exists()
    assert result.returncode == 0, result.stdout + result.stderr


def test_approve_only_rechecks_ready_event_after_reading_the_check(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS"}],
             "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(
        tmp_path, after, approve_only=True, second_ready_during_dod_read=True,
        ready_offset=0, pass_dod_offset=5,
    )
    output = result.stdout + result.stderr
    assert ready.exists()
    assert result.returncode != 0, output
    assert "dod/ready-for-review still red and not re-run since ready" in output


def test_landing_paths_wait_for_pass_when_pre_ready_failure_shares_ready_timestamp(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS",
                                     "detailsUrl": "https://example.test/runs/3"}], "mergedBy": None, "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, pre_ready_failure_then_pass=True, ready_offset=0,
            pre_ready_dod_equal_ready_timestamp=True,
        )
        assert ready.exists()
        assert result.returncode == 0, result.stdout + result.stderr
        if not approve_only:
            assert (ready.parent / "merge-attempted").exists()


def test_landing_paths_rechecks_a_second_ready_event(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS"}],
             "mergedBy": None, "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, pre_ready_failure_then_pass=True,
            ready_offset=0, pass_dod_offset=5, second_ready_event=True,
        )
        output = result.stdout + result.stderr
        assert ready.exists()
        assert result.returncode != 0, output
        assert "still red and not re-run since ready" in output, output
        assert not (ready.parent / "merge-attempted").exists(), output


def test_landing_paths_wait_when_pass_shares_ready_timestamp(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS"}],
             "mergedBy": None, "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, pre_ready_failure_then_pass=True, ready_offset=0,
            pre_ready_dod_equal_ready_timestamp=True, pass_dod_offset=0,
        )
        output = result.stdout + result.stderr
        assert ready.exists()
        assert result.returncode != 0, output
        assert "dod/ready-for-review still red and not re-run since ready" in output, output
        assert not (ready.parent / "merge-attempted").exists(), output


def test_landing_paths_wait_on_failure_that_started_before_ready(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS"}], "mergedBy": None,
             "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, fresh_dod_failure=True, fresh_dod_offset=-2, ready_offset=0,
        )
        assert ready.exists()
        assert result.returncode != 0, result.stdout + result.stderr
        assert "dod/ready-for-review still red and not re-run since ready" in result.stdout + result.stderr


def test_landing_paths_stop_on_failure_with_later_ready_timestamp(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [], "mergedBy": None, "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, fresh_dod_failure=True, fresh_dod_offset=1, ready_offset=0,
        )
        assert ready.exists()
        assert result.returncode != 0, result.stdout + result.stderr
        assert "dod/ready-for-review failed after ready" in result.stdout + result.stderr


def test_landing_paths_wait_until_limit_for_pre_ready_failure_with_ready_timestamp_tie(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [], "mergedBy": None, "mergeCommit": None}
    for approve_only in (False, True):
        result, ready = land_with_required_draft_dod(
            tmp_path, after, approve_only=approve_only, pre_ready_failure_persists=True, ready_offset=0,
            pre_ready_dod_equal_ready_timestamp=True,
        )
        output = result.stdout + result.stderr
        assert ready.exists()
        assert result.returncode != 0, output
        assert "dod/ready-for-review still red and not re-run since ready" in output, output


def test_normal_landing_detects_a_fresh_failure_during_the_ready_pause(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "UNSTABLE", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "FAILURE",
                                     "detailsUrl": "https://example.test/runs/2"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(
        tmp_path, after, fresh_dod_failure=True, pause_seconds=10, fresh_dod_offset=0, stale_dod_offset=0
    )
    assert ready.exists()
    assert result.returncode != 0, result.stdout + result.stderr
    assert "dod/ready-for-review failed after ready" in result.stdout + result.stderr
    stale, stale_ready = land_with_required_draft_dod(tmp_path, after, stale_dod_offset=-2, ready_offset=0)
    assert stale_ready.exists()
    assert stale.returncode != 0, stale.stdout + stale.stderr
    assert "dod/ready-for-review still red and not re-run since ready" in stale.stdout + stale.stderr


def test_normal_landing_waits_for_pass_after_a_failure_started_before_ready(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS",
                                     "detailsUrl": "https://example.test/runs/3"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(
        tmp_path, after, pre_ready_failure_then_pass=True, ready_offset=10,
        prior_ready_event=True, ready_event_delayed=True,
    )
    assert ready.exists()
    assert result.returncode == 0, result.stdout + result.stderr
    assert (ready.parent / "merge-attempted").exists()


def test_normal_landing_stops_on_fresh_failure_with_stale_green_rollup(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS",
                                     "detailsUrl": "https://example.test/runs/1"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(tmp_path, after, fresh_dod_failure=True, pause_seconds=10)
    assert ready.exists()
    assert result.returncode != 0, result.stdout + result.stderr
    assert "dod/ready-for-review failed after ready" in result.stdout + result.stderr


def test_normal_landing_waits_for_a_fresh_pending_dod_check(tmp_path):
    head = "a" * 40
    after = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": head,
             "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "",
             "statusCheckRollup": [{"name": "dod/ready-for-review", "conclusion": "SUCCESS",
                                     "detailsUrl": "https://example.test/runs/1"}], "mergedBy": None, "mergeCommit": None}
    result, ready = land_with_required_draft_dod(tmp_path, after, fresh_dod_pending=True)
    assert ready.exists()
    assert not (ready.parent / "merge-attempted").exists(), result.stdout + result.stderr
    assert "dod/ready-for-review" in result.stdout + result.stderr


if __name__ == "__main__":  # the kit runs each test file as a script; the discovery guard wants every test called by name
    test_a_draft_alone_is_no_finding_before_the_review()
    test_another_failure_beside_the_draft_is_still_a_finding()
    test_a_red_check_with_only_the_draft_waits_for_the_land_step()
    test_a_red_check_with_more_than_the_draft_does_not_wait()
    with tempfile.TemporaryDirectory() as d:
        test_land_marks_a_draft_ready_before_requiring_its_dod_check(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_approve_only_waits_when_the_only_dod_result_is_pre_ready(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_approve_only_with_no_required_dod_run_does_not_wait(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_approve_only_stops_on_a_fresh_failed_dod_result_after_ready(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_stop_on_failure_after_ready(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_approve_only_waits_for_pass_after_a_failure_started_before_ready(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_approve_only_rechecks_ready_event_after_reading_the_check(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_wait_for_pass_when_pre_ready_failure_shares_ready_timestamp(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_rechecks_a_second_ready_event(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_wait_when_pass_shares_ready_timestamp(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_wait_on_failure_that_started_before_ready(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_stop_on_failure_with_later_ready_timestamp(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_landing_paths_wait_until_limit_for_pre_ready_failure_with_ready_timestamp_tie(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_normal_landing_detects_a_fresh_failure_during_the_ready_pause(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_normal_landing_waits_for_pass_after_a_failure_started_before_ready(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_normal_landing_stops_on_fresh_failure_with_stale_green_rollup(Path(d))
    with tempfile.TemporaryDirectory() as d:
        test_normal_landing_waits_for_a_fresh_pending_dod_check(Path(d))
    print("draft gate: PASS")
