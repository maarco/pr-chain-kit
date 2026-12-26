"""The shared configuration template with the kit's own prompts beside it, so no second copy of a prompt is tracked."""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs/specs/github-coordination/proposed"


def copy_template(destination):
    # shutil.copy, not copy2: macOS deletes temporary files that look days old, also while a test runs (#929).
    shutil.copytree(TEMPLATE, destination, copy_function=shutil.copy)
    shutil.copytree(ROOT / "chain/prompts", Path(destination) / "prompts", copy_function=shutil.copy)
    (Path(destination) / "prompts/project-field-guide.md").write_text("Report the result line of each check you ran.\n")


if __name__ == "__main__":
    copy_template(sys.argv[1])
