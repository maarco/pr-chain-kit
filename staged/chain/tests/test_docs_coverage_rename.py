"""A renamed doc still satisfies the feature-fragment documentation rule."""
import ast
import pathlib
import subprocess


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_changed_files_keeps_renamed_docs(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "review@example.invalid")
    git(repo, "config", "user.name", "Reviewer")
    (repo / "docs").mkdir()
    (repo / "docs/guide.md").write_text("feature docs\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "feature")
    (repo / "docs/guide.md").rename(repo / "docs/reference.md")
    (repo / "changes").mkdir()
    (repo / "changes/7.added.md").write_text("feature\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "feature with renamed docs")

    checker = pathlib.Path(__file__).with_name("test_docs_coverage.py").read_text()
    tree = ast.parse(checker)
    changed_files = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "changed_files")
    filter_arg = next(node.value for node in ast.walk(changed_files)
                      if isinstance(node, ast.Constant) and isinstance(node.value, str)
                      and node.value.startswith("--diff-filter="))
    files = git(repo, "diff", "--name-only", filter_arg, "main...HEAD").stdout.split()

    assert "docs/reference.md" in files, f"renamed documentation omitted from changed files: {files!r}"


if __name__ == '__main__':  # CI executes each test file directly.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='docs-rename-') as tmp:
        test_changed_files_keeps_renamed_docs(pathlib.Path(tmp))
    print('renamed documentation coverage: PASS')
