"""Regression coverage for inline comments in TOML migration edits."""

from pr_chain_kit.migrations import edit_toml_text


def main():
    cases = [
        ('"pr" # keep the operator explanation', ' # keep the operator explanation'),
        ('"hash # inside"  # outside', '  # outside'),
        ("'hash # inside'\t# café", '\t# café'),
        ('"escaped \\\" # inside" # outside', ' # outside'),
        ('["#", "value"] # list comment', ' # list comment'),
        ('"hash # inside"', ''),
        ('"pr"#adjacent', '#adjacent'),
        ('"""quoted " # inside""" # outside', ' # outside'),
    ]
    for value, comment in cases:
        original = f'[land]\n  mode = {value}\n'
        expected = f'[land]\n  mode = "batch"{comment}\n'
        result = edit_toml_text(original, set_values={"land.mode": "batch"})
        assert result == expected, (original, result, expected)
        assert edit_toml_text(result, set_values={"land.mode": "batch"}) == expected
    original = '[land]\r\nmode = "pr" # keep\r\n'
    assert edit_toml_text(original, set_values={"land.mode": "batch"}) == (
        '[land]\r\nmode = "batch" # keep\r\n'
    )
    assert edit_toml_text('', set_values={"land.mode": "batch"}) == '[land]\nmode = "batch"\n'
    print('inline comment migration: ok')


if __name__ == '__main__':
    main()
