"""Detection and dry-run auth checks do not refresh GitHub credentials (#606)."""

import pathlib
import tempfile

import test_init_flags as fixture


GH = """#!/bin/sh
case "$*" in
  "auth status") mkdir -p "${REFRESH_FILE%/*}"; echo refreshed > "$REFRESH_FILE"; printf 'Logged in to github.com account alice (keyring)\\nLogged in to github.com account review-bot (keyring)\\n' ;;
  "auth status --no-refresh") printf 'Logged in to github.com account alice (keyring)\\nLogged in to github.com account review-bot (keyring)\\n' ;;
  "auth token --no-refresh"|"auth token --no-refresh --user alice"|"auth token --no-refresh --user review-bot") echo token ;;
  "auth token --user alice"|"auth token --user review-bot") mkdir -p "${REFRESH_FILE%/*}"; echo refreshed > "$REFRESH_FILE"; echo token ;;
  "api "*)
    if [ -z "$GH_TOKEN" ]; then mkdir -p "${REFRESH_FILE%/*}"; echo refreshed > "$REFRESH_FILE"; fi
    exec /bin/sh -c 'case "$*" in *rules/branches*) cat "$RULES" ;; *required_status_checks*) cat "$PROTECTION" ;; *"api user"*) echo alice ;; esac' sh "$@" ;;
esac
"""


def main():
    with tempfile.TemporaryDirectory(prefix="init-detect-readonly-") as raw:
        env, repo, config = fixture.setup(pathlib.Path(raw))
        gh = pathlib.Path(env["PATH"].split(":", 1)[0]) / "gh"
        gh.write_text(GH)
        gh.chmod(0o755)
        refresh_file = pathlib.Path(env["XDG_CONFIG_HOME"]) / "gh" / "hosts.yml"
        env["REFRESH_FILE"] = str(refresh_file)

        result = fixture.init(env, repo, "--detect")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not refresh_file.exists(), "--detect refreshed GitHub authentication state"

        result = fixture.init(env, repo, "--dry-run", "--yes", "--approver", "review-bot")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not refresh_file.exists(), "--dry-run refreshed GitHub authentication state"
        assert not config.exists(), "--dry-run wrote configuration files"
    print("init detect and dry-run auth status: read-only")


if __name__ == "__main__":
    main()
