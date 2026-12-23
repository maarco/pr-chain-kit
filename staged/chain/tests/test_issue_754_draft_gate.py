"""A repository's gate may check for drafts: the land step marks a pull request ready, so it is no finding before the review (#754)."""
import fixture_config  # noqa: F401,I001  (first: it points the kit at a throwaway configuration)

import tempfile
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


if __name__ == "__main__":  # the kit runs each test file as a script; the discovery guard wants every test called by name
    test_a_draft_alone_is_no_finding_before_the_review()
    test_another_failure_beside_the_draft_is_still_a_finding()
    test_a_red_check_with_only_the_draft_waits_for_the_land_step()
    test_a_red_check_with_more_than_the_draft_does_not_wait()
    print("draft gate: PASS")
