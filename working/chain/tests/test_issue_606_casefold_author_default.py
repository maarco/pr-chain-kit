"""A case variant of the author login is not an approver default (#606)."""

import json
import pathlib
import tempfile

import test_init_flags as fixture


def main():
    with tempfile.TemporaryDirectory(prefix="casefold-author-default-") as raw:
        env, repo, config = fixture.setup(pathlib.Path(raw))
        gh = pathlib.Path(env["PATH"].split(":", 1)[0]) / "gh"
        gh.write_text(gh.read_text().replace(
            '"auth token --no-refresh --user alice"',
            '"auth token --no-refresh --user alice"|"auth token --no-refresh --user Alice"'))
        result = fixture.init(env, repo, "--author", "Alice", answers="\n\n\n\n")
        assert result.returncode == 0, result.stdout + result.stderr
        settings = json.loads((config / "settings.json").read_text())
        assert settings["accounts"]["merger"] == "review-bot", settings["accounts"]
    print("init approver default skips case variants of author: ok")


if __name__ == "__main__":
    main()
