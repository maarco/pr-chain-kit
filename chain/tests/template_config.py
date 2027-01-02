"""The shared configuration template with the kit's own prompts beside it, so no second copy of a prompt is tracked."""
import errno
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs/specs/github-coordination/proposed"


def _copy_file(source, destination):
    copied = shutil.copy(source, destination)
    # Preserve copy2's extended attributes and file flags without restoring the stale access time.
    shutil._copyxattr(source, destination)
    source_stat = os.stat(source)
    if hasattr(os, "chflags") and hasattr(source_stat, "st_flags"):
        try:
            os.chflags(destination, source_stat.st_flags)
        except OSError as error:
            if error.errno not in (errno.EOPNOTSUPP, errno.ENOTSUP):
                raise
    return copied


def copy_template(destination):
    # shutil.copy, not copy2: macOS deletes temporary files that look days old, also while a test runs (#929).
    shutil.copytree(TEMPLATE, destination, copy_function=_copy_file)
    shutil.copytree(ROOT / "chain/prompts", Path(destination) / "prompts", copy_function=_copy_file)
    (Path(destination) / "prompts/project-field-guide.md").write_text("Report the result line of each check you ran.\n")


if __name__ == "__main__":
    copy_template(sys.argv[1])
