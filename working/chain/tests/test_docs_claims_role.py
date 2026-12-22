"""README model roles must appear in the model-role list (#573)."""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile


def test_unrelated_ui_text_does_not_count_as_a_model_role():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        names = (
            "README.md",
            "docs/OPERATOR.md",
            "chain/config.py",
            "chain/models.json",
            "chain/commands.json",
            "chain/tests/test_docs_claims.py",
            "bin/pr-chain",
            "pr_chain_kit/cli.py",
        )
        for name in names:
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, dest)

        readme = (root / "README.md").read_text()
        roles = "(build, scout, review, fix, gate, addendum, ui, escalate, redesign)"
        assert roles in readme
        (root / "README.md").write_text(readme.replace(roles, roles.replace(", ui,", ",")))

        layout = re.search(r"^## Layout\n\n```\n(.*?)\n```", readme, re.DOTALL | re.MULTILINE)
        assert layout is not None
        for path in re.findall(r"^(\S+)\s{2,}", layout.group(1), re.MULTILINE):
            target = root / path
            if path.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                (target / ".probe").write_text("tracked")
            elif not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("tracked")

        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README names the non-Claude model roles" in result.stdout, (
            "docs gate accepted an omitted model role:\n" + result.stdout
        )


if __name__ == "__main__":
    test_unrelated_ui_text_does_not_count_as_a_model_role()
