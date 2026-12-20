"""Mixed-platform failures must reach the fixer on a host that can reproduce them."""

import tempfile
from pathlib import Path

from test_issue_133_agent_run_cap import run_probe


def test_mixed_and_foreign_only_failures(tmp_path):
    run_probe(tmp_path, '''
module.sys.platform = "linux"
jobs = [
    {"id": 1, "name": "Linux tests", "labels": ["ubuntu-latest"], "conclusion": "failure"},
    {"id": 2, "name": "macOS tests", "labels": ["macos-latest"], "conclusion": "failure"},
    {"id": 3, "name": "other macOS tests", "labels": ["macos-latest"], "conclusion": "failure"},
]
module.gh_json = lambda *_args: {"jobs": jobs}
def check(job_id):
    return {"name": "ci/tests", "detailsUrl": f"https://example.invalid/actions/runs/12/job/{job_id}"}
assert module.foreign_platform_ci_failures([check(1), check(2)]) == [], "mixed failures must reach the fixer"
assert module.foreign_platform_ci_failures([check(2), check(1)]) == [], "job order must not matter"
assert module.foreign_platform_ci_failures([check(2), check(3)]) == [
    "macOS tests (macOS)", "other macOS tests (macOS)"
]
assert module.foreign_platform_ci_failures([]) == []
''')


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        test_mixed_and_foreign_only_failures(Path(directory))
    print("issue 223 mixed-platform CI: passed")
