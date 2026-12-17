"""Managed releases must include the issue-branch module loaded by the board."""
import importlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
updates = importlib.import_module("pr_chain_kit.updates")

with tempfile.TemporaryDirectory(prefix="issue-453-release-validation-") as directory:
    release = Path(directory)
    (release / "pr_chain_kit").mkdir()
    (release / "pr_chain_kit" / "__init__.py").write_text('__version__ = "0.2.0"\n')
    (release / "pr_chain_kit" / "cli.py").write_text(
        "from pathlib import Path\nprint(Path(__file__).resolve().parent.parent)\n"
    )

    required_files = (
        "bin/pr-chain",
        "bin/pr-chain-loop",
        "bin/pr-chain-board",
        "chain/board/config.html",
        "chain/board_actions.py",
        "chain/board/cache.js",
        "chain/board/actions.js",
        "chain/board/runs.js",
        "chain/board/repo.js",
    )
    for name in required_files:
        path = release / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    for name in updates.CONTROL_MODULES:
        if name == "issue_branches.py":
            continue
        path = release / "chain" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")

    try:
        updates._validate_files(release, "0.2.0")
    except RuntimeError as error:
        assert "issue_branches.py" in str(error), error
    else:
        raise AssertionError("release validation accepted a release without chain/issue_branches.py")
