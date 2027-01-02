"""A review finding about the PR title has a route that changes the title."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
with tempfile.TemporaryDirectory() as temp:
    os.environ["KIT_WORK"] = temp + "/work"
    os.environ["PR_CHAIN_WT_ROOT"] = temp + "/wt"
    loader = importlib.machinery.SourceFileLoader("issue1286", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    __import__("gh_legacy").offline()  # no test reaches the real gh (#353)

    for role in ("fix", "review-fix", "redesign", "review", "gate", "addendum"):
        files, _ = pc._shared_output_allowlist(role, ["new-pr-title.md"])
        assert files == ["new-pr-title.md"], (role, files)

    d = Path(temp) / "round"
    d.mkdir()
    assert "new-pr-title.md" in pc.pr_body_guidance({"title": "old", "author": {"login": "a"}, "files": []}, d)

    calls, rows = [], []
    pc.sh = lambda *a, **kw: calls.append(a) or SimpleNamespace(returncode=0, stdout="", stderr="")
    pc.ledger = lambda **kw: rows.append(kw)

    assert pc.post_pr_text(7, d) is False and not calls, "nothing written, nothing sent"

    (d / "new-pr-title.md").write_text("\n  docs: say what changed  \nsecond line\n")
    assert pc.post_pr_text(7, d) is True
    assert calls == [("gh", "pr", "edit", "7", "-R", pc.REPO, "--title", "docs: say what changed")], calls
    assert rows[-1]["stage"] == "pr-title"

    calls.clear()
    (d / "new-pr-title.md").write_text(" \n")
    assert pc.post_pr_text(7, d) is False and not calls, "an empty title is never sent"
    assert "empty" in rows[-1]["tail"]

    (d / "new-pr-body.md").write_text("new body\n")
    (d / "new-pr-title.md").write_text("fix: both")
    assert pc.post_pr_text(7, d) is True
    assert [c[6] for c in calls] == ["--body-file", "--title"], calls
    # shared mode: the write has one observable end state, so an interrupted one reconciles from GitHub
    import json
    import sys
    sys.path.insert(0, str(root / "chain"))
    import github
    import shared_publisher
    argv = ["gh", "pr", "edit", "7", "-R", "o/r", "--title", "fix: both"]
    details = shared_publisher._state_details(argv, "o/r")
    assert details == {"repository": "o/r", "number": 7, "action": "title", "title": "fix: both"}, details
    for shown, expected in (("fix: both", True), ("old", False)):
        github.run = lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps({"title": shown, "state": "open"}))
        assert (shared_publisher._observe_state(details) is not shared_publisher.Unknown) is expected, shown

    pc.sh = lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="permission denied")
    for filename in ("new-pr-title.md", "new-pr-body.md"):
        for existing in (d / "new-pr-title.md", d / "new-pr-body.md"):
            existing.unlink(missing_ok=True)
        (d / filename).write_text("replacement text\n")
        assert pc.post_pr_text(7, d) is False, filename
print("title route checks passed")
