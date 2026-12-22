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

        # A key body swapped in under an inherited PEM header is a new secret.
        header = "-----BEGIN RSA " + "PRIVATE KEY-----"
        footer = "-----END RSA " + "PRIVATE KEY-----"
        pem_base = commit(repo, f"{header}\nfakebody\n{footer}\n", "pem base")
        pem_edit = commit(repo, f"{header}\nfakebody\n{footer}\nOTHER = 1\n", "pem edit")
        pem_swap = commit(repo, f"{header}\nrealbody\n{footer}\nOTHER = 1\n", "pem swap")
        assert not rejected(lambda: checkpoint._check_tree(repo, tree(pem_base), tree(pem_edit), **limits)), \
            "checkpoint rejected an edit next to an inherited PEM block"
        assert rejected(lambda: checkpoint._check_tree(repo, tree(pem_edit), tree(pem_swap), **limits)), \
            "checkpoint accepted a new key body under an inherited PEM header"
        assert rejected(lambda: shared_worker._validate_worker_commit_history(
            repo, pem_edit, pem_swap, (), max_file_bytes=1 << 20)), \
            "worker commit accepted a new key body under an inherited PEM header"

        # A header with no END line has no knowable body, so anything added below it stays rejected (fail closed):
        # a key body can follow after a blank or comment line, which no line-shape rule can tell from code.
        bare = commit(repo, f"{header}\n", "bare header")
        bare_key = commit(repo, f"{header}\n\nMIIEowIBAAKCAQEA\n", "bare key after a blank line")
        bare_edit = commit(repo, f"{header}\nOTHER = 1\n", "bare edit")
        assert rejected(lambda: checkpoint._check_tree(repo, tree(bare), tree(bare_key), **limits)), \
            "checkpoint accepted a key body after a blank line under an inherited header with no END line"
        assert rejected(lambda: checkpoint._check_tree(repo, tree(bare), tree(bare_edit), **limits)), \
            "an edit below a header with no END line must stay rejected"

        merge_repo = Path(tmp) / "merge"
        merge_repo.mkdir()
        git(merge_repo, "init", "-q")
        git(merge_repo, "config", "user.email", "t@example.invalid")
        git(merge_repo, "config", "user.name", "t")
        merge_base = commit(merge_repo, "baseline\n", "base")
        prefix = "AKIA" + "ABCDEFGH"
        suffix = "IJKLMNOP"
        git(merge_repo, "checkout", "-q", "-b", "left")
        commit(merge_repo, prefix, "left fragment")
        git(merge_repo, "checkout", "-q", "-b", "right", merge_base)
        commit(merge_repo, suffix, "right fragment")
        git(merge_repo, "checkout", "-q", "left")
        merge = subprocess.run(
            ["git", "-C", str(merge_repo), "merge", "--no-commit", "--no-ff", "right"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert merge.returncode == 1, merge.stderr
        merge_head = commit(merge_repo, FAKE_KEY, "merge key")
        assert len(git(merge_repo, "rev-list", "--parents", "-n", "1", merge_head).split()) == 3
        assert rejected(lambda: shared_worker._validate_worker_commit_history(
            merge_repo, merge_base, merge_head, (), max_file_bytes=1 << 20)), \
            "worker merge accepted a new key assembled across parent contents"
    print("test_issue_517_inherited_fixture_secrets: ok")


if __name__ == "__main__":
    main()
