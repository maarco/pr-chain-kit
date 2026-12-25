"""Init rejects blank check input and preserves explicit JSON empty arrays (#606)."""

import json
import pathlib
import tempfile

import test_init_flags as fixture


def main():
    with tempfile.TemporaryDirectory(prefix="empty-init-checks-") as raw:
        root = pathlib.Path(raw)
        for index, check_input in enumerate((",", " , ")):
            folder = root / str(index)
            folder.mkdir()
            env, repo, config = fixture.setup(folder, rules=[])
            result = fixture.init(env, repo, "--yes", "--approver", "review-bot", "--checks", check_input)
            output = result.stdout + result.stderr
            assert result.returncode != 0 and "--checks" in output and not config.exists(), (
                f"--yes accepted empty checks {check_input!r}: returncode={result.returncode}, output={output!r}"
            )

        for index, check_input in enumerate(("[]", "[ ]", "json: [ ]"), start=2):
            folder = root / str(index)
            folder.mkdir()
            env, repo, config = fixture.setup(folder, rules=[])
            result = fixture.init(env, repo, "--yes", "--approver", "review-bot", "--checks", check_input)
            assert result.returncode == 0 and config.exists(), (
                f"explicit JSON empty array was rejected: {check_input!r}, output={result.stdout + result.stderr!r}"
            )
            settings = json.loads((config / "settings.json").read_text())
            assert settings["accounts"]["checks"] == [], settings["accounts"]

        folder = root / "interactive"
        folder.mkdir()
        env, repo, config = fixture.setup(folder, rules=[])
        result = fixture.init(env, repo, "--checks", ",", answers="\n\n\n\n")
        output = result.stdout + result.stderr
        assert result.returncode != 0 and "--checks" in output and not config.exists(), (
            f"interactive init accepted empty checks: returncode={result.returncode}, output={output!r}"
        )
    print("init rejects check answers that parse to an empty list: ok")


if __name__ == "__main__":
    main()
