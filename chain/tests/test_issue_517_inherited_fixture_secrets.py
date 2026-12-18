"""#517: a changed file is rejected only for secret-like content its previous version lacked."""
import fixture_config  # noqa: I001

import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared_checkpoint as checkpoint
import shared_worker

# Built at runtime so this file itself never matches the secret patterns.
FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
NEW_KEY = "AKIA" + "QRSTUVWXYZABCDEF"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo, text, message):
    (repo / "fixture.py").write_text(text)
    git(repo, "add", "fixture.py")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def rejected(call):
    try:
        call()
    except (checkpoint.CheckpointPolicyError, shared_worker.WorkerIsolationError):
        return True
    return False


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "config", "user.name", "t")
        base = commit(repo, f"KEY = '{FAKE_KEY}'\n", "base")
        edit = commit(repo, f"KEY = '{FAKE_KEY}'\nOTHER = 1\n", "edit")
        leak = commit(repo, f"KEY = '{FAKE_KEY}'\nOTHER = '{NEW_KEY}'\n", "leak")

        def tree(rev):
            return git(repo, "rev-parse", f"{rev}^{{tree}}")

        limits = {"exclusions": (), "max_file_bytes": 1 << 20}
        assert not rejected(lambda: checkpoint._check_tree(repo, tree(base), tree(edit), **limits)), \
            "checkpoint rejected an edit to a file whose fake key is already in the base"
        assert rejected(lambda: checkpoint._check_tree(repo, tree(edit), tree(leak), **limits)), \
            "checkpoint accepted a new secret-like string"

        assert not rejected(lambda: shared_worker._validate_worker_commit_history(
            repo, base, edit, (), max_file_bytes=1 << 20)), \
            "worker commit rejected for a fake key it did not add"
        assert rejected(lambda: shared_worker._validate_worker_commit_history(
            repo, edit, leak, (), max_file_bytes=1 << 20)), \
            "worker commit accepted with a new secret-like string"
    print("test_issue_517_inherited_fixture_secrets: ok")


if __name__ == "__main__":
    main()
