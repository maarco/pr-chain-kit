import importlib.util
from pathlib import Path

import pytest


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


def test_check_and_build_reject_symlink_entry_without_touching_target(tmp_path: Path, capsys) -> None:
    changelog_path = tmp_path / "CHANGELOG.md"
    original_changelog = "## [Unreleased]\n"
    changelog_path.write_text(original_changelog, encoding="utf-8")
    changes = tmp_path / "changes"
    changes.mkdir()
    source = tmp_path / "source.md"
    original_source = "- unrelated source text\n"
    source.write_text(original_source, encoding="utf-8")
    entry_path = changes / "7.fixed.md"
    entry_path.symlink_to(source)

    script = Path(__file__).parents[1] / "scripts" / "changelog.py"
    spec = importlib.util.spec_from_file_location("changelog", script)
    assert spec is not None and spec.loader is not None
    changelog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(changelog)

    message = "changes/7.fixed.md: symlinks are not allowed for changelog entries"
    assert changelog.main(["check"], root=tmp_path) == 1
    assert capsys.readouterr().err.strip() == message
    with pytest.raises(SystemExit) as error:
        changelog.main(["build"], root=tmp_path)
    assert str(error.value) == message
    assert changelog_path.read_text(encoding="utf-8") == original_changelog
    assert source.read_text(encoding="utf-8") == original_source
    assert entry_path.is_symlink()
