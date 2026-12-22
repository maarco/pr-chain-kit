"""README sandbox claims must track the available reviewer policy (#573)."""
import io
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile


def test_removed_sandbox_backend_is_rejected_by_docs_gate():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")
        shutil.copyfile(source / "chain/tests/test_docs_claims.py",
                        root / "chain/tests/test_docs_claims.py")

        cli_path = root / "bin/pr-chain"
        cli = cli_path.read_text()
        assert "linux-bwrap-ro-bind-v1" in cli
        cli_path.write_text(cli.replace("linux-bwrap-ro-bind-v1", "linux-read-only-v1"))

        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README sandbox backends match READ_ONLY_POLICY" in result.stdout, (
            "README still claims bwrap after READ_ONLY_POLICY stopped supporting it:\n" + result.stdout
        )


if __name__ == "__main__":
    test_removed_sandbox_backend_is_rejected_by_docs_gate()
