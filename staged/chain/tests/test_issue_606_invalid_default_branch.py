"""Init refuses default-branch options that cannot name a Git branch (#606)."""

import pathlib
import tempfile

import test_init_flags as fixture


def main():
    cases = (" ", "bad branch", "bad..branch")
    with tempfile.TemporaryDirectory(prefix="invalid-default-branch-") as raw:
        root = pathlib.Path(raw)
        for index, branch in enumerate(cases):
            folder = root / str(index)
            folder.mkdir()
            env, repo, config = fixture.setup(folder)
            result = fixture.init(env, repo, "--yes", "--approver", "review-bot", "--default-branch", branch,
                                  "--checks", "ci/tests")
            output = result.stdout + result.stderr
            assert result.returncode != 0 and "--default-branch" in output, output
            assert not config.exists(), output
    print("invalid default branch options: refused")


if __name__ == "__main__":
    main()
