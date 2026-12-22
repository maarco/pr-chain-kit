"""The docs gates must catch removed README test instructions."""
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]


def test_docs_gates_reject_missing_readme_test_targets():
    with tempfile.TemporaryDirectory() as temp:
        snapshot = Path(temp)
        archive = subprocess.check_output(["git", "-C", str(root), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(snapshot, filter="data")

        shutil.copyfile(root / "chain/tests/test_docs_claims.py",
                        snapshot / "chain/tests/test_docs_claims.py")
        readme_path = snapshot / "README.md"
        readme = readme_path.read_text()
        assert "chain/check_test_discovery.py" in readme
        assert "starter-pack/tests" in readme
        readme = readme.replace("chain/check_test_discovery.py", "omitted")
        readme = readme.replace("starter-pack/tests", "omitted")
        readme_path.write_text(readme)

        subprocess.run(["git", "init", "-q"], cwd=snapshot, check=True)
        subprocess.run(["git", "add", "-A"], cwd=snapshot, check=True)
        results = [
            subprocess.run([sys.executable, "-B", f"chain/tests/{name}"], cwd=snapshot,
                           capture_output=True, text=True, check=False)
            for name in ("test_docs_claims.py", "test_docs_coverage.py")
        ]
        assert any(result.returncode != 0 for result in results), (
            "README test targets were removed, but both docs gates passed"
        )


def test_docs_gate_rejects_removed_ci_test_targets():
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")
        shutil.copyfile(source / "chain/tests/test_docs_claims.py",
                        root / "chain/tests/test_docs_claims.py")

        workflow_path = root / ".github/workflows/ci.yml"
        workflow = workflow_path.read_text()
        target = "          if [ -d starter-pack/tests ]; then targets+=(starter-pack/tests); fi\n"
        assert target in workflow
        workflow_path.write_text(workflow.replace(target, ""))

        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README test targets match CI workflow" in result.stdout, (
            "README still claims CI runs starter-pack/tests, but the workflow no longer does:\n" + result.stdout
        )


def test_docs_gate_rejects_commented_out_ci_test_targets():
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")
        shutil.copyfile(source / "chain/tests/test_docs_claims.py",
                        root / "chain/tests/test_docs_claims.py")

        workflow_path = root / ".github/workflows/ci.yml"
        workflow = workflow_path.read_text()
        target = "          if [ -d starter-pack/tests ]; then targets+=(starter-pack/tests); fi\n"
        assert target in workflow
        workflow_path.write_text(workflow.replace(
            target, "          # disabled target: targets+=(starter-pack/tests)\n"))

        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README test targets match CI workflow" in result.stdout, (
            "README still claims CI runs starter-pack/tests when the target is only a YAML shell comment:\n"
            + result.stdout
        )


if __name__ == "__main__":
    test_docs_gates_reject_missing_readme_test_targets()
    test_docs_gate_rejects_removed_ci_test_targets()
    test_docs_gate_rejects_commented_out_ci_test_targets()
