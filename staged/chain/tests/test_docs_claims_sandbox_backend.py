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
        policy = (
            'READ_ONLY_POLICY = ("macos-path-write-deny-v1" if shutil.which("sandbox-exec") else\n'
            '                    "linux-bwrap-ro-bind-v1" if shutil.which("bwrap") else "post-run-clean-check-v1")'
        )
        assert policy in cli
        cli_path.write_text(cli.replace(
            policy,
            'READ_ONLY_POLICY = ("macos-path-write-deny-v1" if shutil.which("sandbox-exec") else '
            '"post-run-clean-check-v1")',
        ))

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


def test_added_sandbox_backend_is_rejected_by_docs_gate():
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
        policy = (
            'READ_ONLY_POLICY = ("macos-path-write-deny-v1" if shutil.which("sandbox-exec") else\n'
            '                    "linux-bwrap-ro-bind-v1" if shutil.which("bwrap") else "post-run-clean-check-v1")'
        )
        assert policy in cli
        cli_path.write_text(cli.replace(
            policy,
            'READ_ONLY_POLICY = ("macos-path-write-deny-v1" if shutil.which("sandbox-exec") else\n'
            '                    "linux-firejail-ro-bind-v1" if shutil.which("firejail") else\n'
            '                    "linux-bwrap-ro-bind-v1" if shutil.which("bwrap") else "post-run-clean-check-v1")',
        ))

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
            "docs gate accepted an undocumented firejail backend:\n" + result.stdout
        )


def test_stale_linux_require_sandbox_claim_is_rejected():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")

        readme_path = root / "README.md"
        readme = readme_path.read_text()
        old = "neither is installed they refuse to start unless `[agent] require_sandbox = false`; then only the post-run"
        new = "Linux requires `[agent] require_sandbox = false` even with `bwrap`; then only the post-run"
        assert old in readme
        readme_path.write_text(readme.replace(old, new, 1))

        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README sandbox fallback claim matches source" in result.stdout, (
            "README falsely requires require_sandbox=false on Linux with bwrap, but the docs gate passed:\n"
            + result.stdout
        )


if __name__ == "__main__":
    test_removed_sandbox_backend_is_rejected_by_docs_gate()
    test_added_sandbox_backend_is_rejected_by_docs_gate()
    test_stale_linux_require_sandbox_claim_is_rejected()
