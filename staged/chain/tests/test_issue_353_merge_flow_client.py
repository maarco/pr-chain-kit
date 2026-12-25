"""Merge-flow list and review reads must use the shared conditional GitHub client."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merge_flow


def test_open_prs_uses_client_for_list_checks_and_reviews(monkeypatch):
    calls = []

    class Client:
        def prs(self, **kwargs):
            calls.append(("prs", kwargs))
            return [{"number": 17, "isDraft": False, "reviewDecision": "APPROVED", "headRefOid": "a" * 40}]

        def checks(self, sha, **kwargs):
            calls.append(("checks", sha))
            return [{"name": "ci/test", "status": "COMPLETED", "conclusion": "SUCCESS"}]

        def get_pages(self, path, **kwargs):
            if "/timeline" in path:
                calls.append(("timeline", path, kwargs))
                return []
            calls.append(("reviews", path, kwargs))
            return [{"state": "APPROVED", "commit_id": "b" * 40}]

    monkeypatch.setattr(merge_flow, "_client_for", lambda repo: Client(), raising=False)
    monkeypatch.setattr(merge_flow.github, "run", lambda *args, **kwargs: type("P", (), {"stdout": "[]"})())
    rows = merge_flow._gh_open_prs("owner/repo")
    assert rows == [{"number": 17, "isDraft": False, "reviewDecision": "APPROVED", "headRefOid": "a" * 40,
                    "statusCheckRollup": [{"name": "ci/test", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                    "approvedCommits": ["b" * 40], "approvedBases": []}]
    assert [call[0] for call in calls] == ["prs", "checks", "reviews", "timeline"]
