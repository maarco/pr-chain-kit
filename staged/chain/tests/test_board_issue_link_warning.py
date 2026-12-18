"""The PR detail does not claim landing needs an issue link: the chain has no such rule, and a target repo's own gate
(for example sample app's DoD check) already shows as a failing check. When landing really refuses, the chain's stop
reason carries it and the page shows that step. Stub-only: reads the page source."""
import pathlib
import sys

page = (pathlib.Path(__file__).resolve().parents[1] / "board/prs.html").read_text()
fails = []
for name, ok in [("no unsupported missing-issue warning", "the description links no issue, and landing refuses that" not in page),
                 ("the Linked Issues row says only none", "landing needs one" not in page),
                 ("a real refusal still shows its step", "The description links no issue." in page)]:
    print(("ok   " if ok else "FAIL ") + name)
    ok or fails.append(name)
print("\nFAILED: " + ", ".join(fails) if fails else "\nall issue-link warning checks passed")
sys.exit(1 if fails else 0)
