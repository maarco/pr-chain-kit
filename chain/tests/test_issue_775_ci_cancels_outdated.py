"""#775: a push to a pull request left the tests of its old commit running, and they kept a self-hosted Mac busy. A new push
cancels them. A run without a pull request (main, release, nightly) shares its group with no other run."""
import pathlib
import re

ci = (pathlib.Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text()
block = re.search(r"(?m)^concurrency:\n  group: (.+)\n  cancel-in-progress: true$", ci)
assert block, "ci.yml must cancel the open run of a group when a new one starts"
parts = re.fullmatch(r"(\S*)\$\{\{ (\S+) \|\| (\S+) \}\}", block.group(1))
assert parts, f"unexpected group: {block.group(1)}"


def group(pull_request, run):
    """The group as GitHub works it out: the first value that is not empty."""
    values = {"github.event.pull_request.number": pull_request, "github.run_id": run}
    return parts.group(1) + str(values[parts.group(2)] or values[parts.group(3)])


assert group(747, 1) == group(747, 2), "two pushes of one pull request share a group"
assert group(747, 1) != group(765, 2), "two pull requests never share a group"
assert group(None, 1) != group(None, 2), "runs without a pull request never share a group"
print("PASS")
