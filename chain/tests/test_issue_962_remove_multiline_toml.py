"""Removing a migration setting drops its complete TOML assignment."""

import importlib
import pathlib
import sys
import tomllib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
edit_toml_text = importlib.import_module("pr_chain_kit.migrations").edit_toml_text


def main():
    prefix = "[settings]\nkeep = 1\n"
    suffix = "# keep this comment\nnext = true\n[other]\nremove_me = 42\n"
    cases = [
        'remove_me = [\n  "one",\n  "two",\n]\n',
        '  "remove_me" = [\n  ["#]", "two"], # ]\n  ["three"]\n] # obsolete\n',
        "remove_me = '''first line\n[looks_like_a_table]\nlast line'''\n",
        '\'remove_me\' = """first line\n# inside\nlast line""" # obsolete\n',
    ]
    for assignment in cases:
        for newline in ("\n", "\r\n"):
            original = (prefix + assignment + suffix).replace("\n", newline)
            expected = (prefix + suffix).replace("\n", newline)
            result = edit_toml_text(original, remove_keys=["settings.remove_me"])
            assert result == expected, (original, result, expected)
            assert tomllib.loads(result)["settings"] == {"keep": 1, "next": True}

    original = prefix + "remove_me = [\n  1,\n  2\n]"
    assert edit_toml_text(original, remove_keys=["settings.remove_me"]) == prefix
    print("multiline assignment removal: ok")


if __name__ == "__main__":
    main()
