"""#539: tracked env templates and source modules named secrets/credentials do not block a worker."""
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

ORDINARY = (
    ".env.example", ".env.release.example", "web/.env.sample", ".env.template",
    "pkg/src/config/secrets.py", "web/lib/credentials.ts", "web/secrets.service.ts",
    "web/app/api/secrets/route.ts", "web/components/secrets/secret-form.tsx", "lib/credentials/store.py",
)
PRIVATE = (
    ".env", ".env.local", ".env.production", ".envrc", "web/.env", ".env.example.local", ".env.py",
    "secrets.json", "secrets.yaml", "secrets", "secrets/prod.json", "secrets/token", "secrets/.env.py", "credentials",
    "credentials.toml", "credentials/key.pem", "id_rsa", "certs/server.pem", "certs/server.key", "store.p12",
    ".ssh/config.py", ".aws/credentials", ".aws/secrets/x.py",
    "credentials.toml/.env.example", ".env.production/settings.py",
    *(f"server{suffix}.ts" for suffix in sorted(checkpoint._PRIVATE_SUFFIXES)), "secrets.pem.py",
    *(f".env{suffix}.example" for suffix in sorted(checkpoint._PRIVATE_SUFFIXES)),
    *(f"secrets{suffix}.py" for suffix in sorted(checkpoint._PRIVATE_SUFFIXES)), "secrets/server.jks.py",
)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(root, names):
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("placeholder\n")
    git(root, "add", "-f", ".")
    git(root, "commit", "-q", "-m", "base")
    return root


def refused(source, destination):
    try:
        shared_worker._private_git_copy(source, destination)
    except shared_worker.WorkerIsolationError as exc:
        return str(exc)
    return None


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        repo = make_repo(tmp / "ordinary", ORDINARY)
        why = refused(repo, tmp / "copy")
        assert why is None, why
        for name in ORDINARY:
            assert (tmp / "copy" / name).is_file(), f"{name} is missing from the worker copy"

        # An edit to a template still reaches the worker and the checkpoint, and its content is still scanned.
        (repo / ".env.example").write_text("PORT=1\n")
        assert refused(repo, tmp / "edited") is None
        assert (tmp / "edited" / ".env.example").read_text() == "PORT=1\n"
        before = git(repo, "rev-parse", "HEAD^{tree}")
        (repo / ".env.example").write_text("KEY=" + "AKIA" + "ABCDEFGHIJKLMNOP\n")
        git(repo, "commit", "-qam", "leak")
        try:
            checkpoint._check_tree(repo, before, git(repo, "rev-parse", "HEAD^{tree}"),
                                   exclusions=(), max_file_bytes=1 << 20)
        except checkpoint.CheckpointPolicyError:
            pass
        else:
            raise AssertionError("a secret added to an env template was accepted")

        for index, name in enumerate(PRIVATE):
            source = make_repo(tmp / f"private-{index}", ("README", name))
            why = refused(source, tmp / f"private-copy-{index}")
            assert why and "private paths" in why, f"{name} was not refused: {why}"
    print("PASS issue #539 private path names")


if __name__ == "__main__":
    main()
