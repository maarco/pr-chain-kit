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


def _disable_workflow_step(workflow, name):
    marker = f"      - name: {name}\n"
    step_start = workflow.index(marker)
    run_start = workflow.index("        run: |\n", step_start) + len("        run: |\n")
    body_end = run_start
    for line in workflow[run_start:].splitlines(keepends=True):
        if line.strip() and not line.startswith("          "):
            break
        body_end += len(line)
    body = workflow[run_start:body_end].rstrip("\n")
    return workflow[:run_start] + "          if false; then\n" + body + "\n          fi\n" + workflow[body_end:]


def test_docs_gate_rejects_disabled_ci_test_steps():
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")

        workflow_path = root / ".github/workflows/ci.yml"
        workflow = workflow_path.read_text()
        workflow = _disable_workflow_step(workflow, "Tests")
        workflow = _disable_workflow_step(workflow, "Pytest tests")
        workflow_path.write_text(workflow)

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
            "README still claims CI runs test targets after both test steps were disabled:\n" + result.stdout
        )


def test_docs_gate_rejects_conditional_or_ignored_ci_test_steps():
    source = Path(__file__).resolve().parents[2]
    cases = (
        ("Tests", "        if: false\n"),
        ("Pytest tests", "        if: false\n"),
        ("Tests", "        continue-on-error: true\n"),
        ("Pytest tests", "        continue-on-error: true\n"),
        ("tests job", "    if: false\n"),
    )
    for name, condition in cases:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
            with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
                bundle.extractall(root, filter="data")

            workflow_path = root / ".github/workflows/ci.yml"
            workflow = workflow_path.read_text()
            marker = "  tests:\n" if name == "tests job" else f"      - name: {name}\n"
            assert marker in workflow
            workflow_path.write_text(workflow.replace(marker, marker + condition, 1))
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "-A"], cwd=root, check=True)
            result = subprocess.run(
                [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            assert result.returncode != 0 and "CI test steps are unconditionally enforced" in result.stdout, (
                f"README test targets passed with {name} disabled or allowed to fail:\n" + result.stdout
            )


def test_docs_gate_rejects_inactive_duplicate_test_step_outside_tests_job():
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
        marker = "      - name: Tests\n"
        start = workflow.index(marker)
        end = workflow.index("\n      - name: Pytest tests", start)
        decoy = workflow[start:end].replace(marker, marker + "        if: false\n", 1)
        tests_job = workflow.index("  tests:\n")
        workflow = workflow[:tests_job] + (
            "  docs-decoy:\n    runs-on: ubuntu-latest\n    steps:\n" + decoy + "\n"
            + workflow[tests_job:]
        )

        tests_job = workflow.index("  tests:\n")
        start = workflow.index(marker, tests_job)
        run = workflow.index("        run: |\n", start)
        end = workflow.index("\n      - name: Pytest tests", run)
        workflow_path.write_text(workflow[:run] + "        run: echo 'tests skipped'" + workflow[end:])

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
            "README test targets passed with only a disabled duplicate Tests step outside the tests job:\n"
            + result.stdout
        )


def test_docs_gate_rejects_negated_readme_ci_target():
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")

        readme_path = root / "README.md"
        readme = readme_path.read_text()
        target_claim = "and `starter-pack/tests`. The suite"
        assert target_claim in readme
        readme_path.write_text(
            readme.replace(target_claim, "The CI job does not run `starter-pack/tests`. The suite", 1)
        )

        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run(
            [sys.executable, "-B", "chain/tests/test_docs_claims.py"],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README test targets match CI workflow" in result.stdout, (
            "README says CI does not run starter-pack/tests, but the docs gate passed:\n" + result.stdout
        )


if __name__ == "__main__":
    test_docs_gates_reject_missing_readme_test_targets()
    test_docs_gate_rejects_removed_ci_test_targets()
    test_docs_gate_rejects_commented_out_ci_test_targets()
    test_docs_gate_rejects_disabled_ci_test_steps()
    test_docs_gate_rejects_conditional_or_ignored_ci_test_steps()
    test_docs_gate_rejects_inactive_duplicate_test_step_outside_tests_job()
    test_docs_gate_rejects_negated_readme_ci_target()
