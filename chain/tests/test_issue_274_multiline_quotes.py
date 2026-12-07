"""Comments after TOML multiline strings with trailing quote characters."""

from pr_chain_kit.migrations import edit_toml_text


def main():
    for quotes in ('"', "'"):
        for count in (4, 5):
            original = '[land]\nmode = ' + quotes * 3 + 'value' + quotes * count + ' # keep\n'
            expected = '[land]\nmode = "batch" # keep\n'
            assert edit_toml_text(original, set_values={"land.mode": "batch"}) == expected
    print('multiline quote comment migration: ok')


if __name__ == '__main__':
    main()
