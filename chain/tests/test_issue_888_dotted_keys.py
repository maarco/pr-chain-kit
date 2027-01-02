"""Config migrations can extend tables defined by dotted keys (#888)."""

import importlib
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
edit_toml_text = importlib.import_module("pr_chain_kit.migrations").edit_toml_text


def main():
    original = 'repo.slug = "owner/name" # keep\n\n[other]\nslug = "unrelated"\n'
    added = edit_toml_text(original, set_values={"repo.checkout": "src"})
    assert added == original.replace("\n\n", '\nrepo.checkout = "src"\n\n')
    updated = edit_toml_text(added, set_values={"repo.slug": "owner/project"})
    assert updated == added.replace("owner/name", "owner/project")
    assert edit_toml_text(updated, set_values={"repo.checkout": "src"}) == updated

    crlf = original.replace("\n", "\r\n")
    assert edit_toml_text(crlf, set_values={"repo.checkout": "src"}) == added.replace("\n", "\r\n")

    # Inside a table only the suffix of a nested path is dotted.
    nested = '[build]\n"repo" . slug = "one" # note\n\n[repo]\nslug = "two"\n'
    values = {"build.repo.slug": "three", "build.repo.checkout": "src"}
    migrated = edit_toml_text(nested, set_values=values)
    assert "# note" in migrated
    assert tomllib.loads(migrated) == {
        "build": {"repo": {"slug": "three", "checkout": "src"}},
        "repo": {"slug": "two"},
    }

    literal = '"build.repo" = 1\nbuild.repo.slug = "one"\n'
    result = edit_toml_text(literal, set_values={"build.repo.checkout": "src"})
    assert result == literal + 'build.repo.checkout = "src"\n'
    # Text in a string does not implicitly declare a table.
    text = 'note = """\nrepo.slug = "example"\n"""\n'
    result = edit_toml_text(text, set_values={"repo.checkout": "src"})
    assert result == text + '\n[repo]\ncheckout = "src"\n'
    example = 'note = """\n[build . "repo"]\n"""\n[build.repo]\nslug = "old" # keep\n'
    assert edit_toml_text(example, set_values={"build.repo.slug": "new"}) == example.replace("old", "new")
    dotted = 'note = """\nrepo.slug = "example"\n"""\nrows = [\n [1, 2]\n]\nrepo.slug = "old" # keep\n'
    assert edit_toml_text(dotted, set_values={"repo.slug": "new"}) == dotted.replace("old", "new")
    # Renaming a dotted setting removes its entire value, including array rows.
    old = '[build]\nrepo.slug = "one"\nrepo . "extra" = [1, # first\n 2] # end\n[other]\na = 1\n'
    renamed = edit_toml_text(old, remove_keys=["build.repo.extra"], set_values={"build.repo.owner": "abc"})
    assert renamed == '[build]\nrepo.slug = "one"\nrepo.owner = "abc"\n[other]\na = 1\n'
    print("dotted key migration: ok")


if __name__ == "__main__":
    main()
