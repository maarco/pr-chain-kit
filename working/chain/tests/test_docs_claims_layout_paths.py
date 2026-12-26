"""The Layout gate checks nested paths named in README.md (#573)."""
import io
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile


def test_missing_nested_layout_path_fails_docs_gate():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")
        nested_path = root / "docs/specs"
        assert nested_path.is_dir()
        shutil.rmtree(nested_path)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run([sys.executable, "-B", "chain/tests/test_docs_claims.py"], cwd=root,
                                capture_output=True, text=True, check=False)
        assert result.returncode != 0 and "every README Layout path exists" in result.stdout, (
            "README still lists missing docs/specs/, but the docs gate passed:\n" + result.stdout
        )


def test_omitted_required_nested_layout_path_fails_docs_gate():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")

        readme_path = root / "README.md"
        readme = readme_path.read_text()
        assert ", ENGINE.md" in readme
        readme_path.write_text(readme.replace(", ENGINE.md", ""))
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run([sys.executable, "-B", "chain/tests/test_docs_claims.py"], cwd=root,
                                capture_output=True, text=True, check=False)
        assert result.returncode != 0 and "required nested README Layout paths" in result.stdout, (
            "docs gate accepted removal of required chain/ENGINE.md:\n" + result.stdout
        )


if __name__ == "__main__":
    test_missing_nested_layout_path_fails_docs_gate()
    test_omitted_required_nested_layout_path_fails_docs_gate()
