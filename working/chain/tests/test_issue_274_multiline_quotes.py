"""Comments after TOML multiline strings with trailing quote characters."""

import importlib
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
edit_toml_text = importlib.import_module("pr_chain_kit.migrations").edit_toml_text


def main():
    for quotes in ('"', "'"):
        for count in (4, 5):
            original = '[land]\nmode = ' + quotes * 3 + 'value' + quotes * count + ' # keep\n'
            expected = '[land]\nmode = "batch" # keep\n'
            assert edit_toml_text(original, set_values={"land.mode": "batch"}) == expected
    original = '[land]\nmode = """first line\nsecond line""" # operator note\n'
    expected = '[land]\nmode = "batch" # operator note\n'
    assert edit_toml_text(original, set_values={"land.mode": "batch"}) == expected
    print('multiline quote comment migration: ok')


if __name__ == '__main__':
    main()
