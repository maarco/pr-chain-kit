"""Init reports an unknown tilde user as invalid path input instead of crashing (#606)."""

import pathlib
import tempfile

import test_init_flags as fixture


def main():
    with tempfile.TemporaryDirectory(prefix="unknown-home-init-") as raw:
        root = pathlib.Path(raw)
        for index, args in enumerate((
            ("--checkout", "~pr-chain-no-such-home-74/project"),
            ("~pr-chain-no-such-home-74/config",),
        )):
            folder = root / str(index)
            folder.mkdir()
            env, repo, config = fixture.setup(folder)
            result = fixture.init(env, repo, "--yes", "--approver", "review-bot", "--checks", "ci/tests", *args)
            output = result.stdout + result.stderr
            assert result.returncode != 0, output
            assert "unknown home directory" in output.lower(), output
            assert "Traceback" not in output, output
            assert not config.exists(), output
    print("init rejects unknown tilde home paths without a traceback: ok")


if __name__ == "__main__":
    main()
