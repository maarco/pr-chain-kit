import importlib.util
from pathlib import Path


def test_build_folds_entries_with_one_configured_changelog_copy(tmp_path: Path) -> None:
    changelog_path = tmp_path / "CHANGELOG.md"
    changelog_path.write_text("## [Unreleased]\n", encoding="utf-8")
    changes = tmp_path / "changes"
    changes.mkdir()
    entry_path = changes / "120.fixed.md"
    entry_path.write_text("- Build works with one changelog copy (#120).\n", encoding="utf-8")

    script = Path(__file__).parents[1] / "scripts" / "changelog.py"
    spec = importlib.util.spec_from_file_location("changelog", script)
    assert spec is not None and spec.loader is not None
    changelog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(changelog)

    assert changelog.main(["build"], root=tmp_path) == 0

    assert changelog_path.read_text(encoding="utf-8") == (
        "## [Unreleased]\n\n### Fixed\n- Build works with one changelog copy (#120).\n"
    )
    assert not entry_path.exists()
