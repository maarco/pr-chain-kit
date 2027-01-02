"""Inspect the GitHub credential used by gh without ever printing credential material."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time

import github

APP_REQUIRED = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "checks": "read",
}
APP_IMPLICIT = {"metadata": "read"}
APP_OPTIONAL = {"commit_statuses": "read", "workflows": "write"}
OAUTH_REQUIRED = {"repo", "workflow"}
LEVEL = {"none": 0, "read": 1, "write": 2, "admin": 3}


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _sign_jwt(message: bytes, private_key: str) -> bytes:
    """Sign with OpenSSL, streaming the key and JWT payload over separate pipes."""
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, message)
    finally:
        os.close(write_fd)
    try:
        proc = subprocess.run(["openssl", "dgst", "-sha256", "-sign", "/dev/stdin", "-binary", f"/dev/fd/{read_fd}"],
                              input=private_key.encode(), capture_output=True, check=False,
                              pass_fds=(read_fd,), timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("OpenSSL could not sign the GitHub App token") from None
    finally:
        os.close(read_fd)
    if proc.returncode:
        raise RuntimeError("OpenSSL could not sign the GitHub App token")
    return proc.stdout


def app_jwt(app_id: str, private_key: str, *, now: int | None = None, signer=_sign_jwt) -> str:
    """Build a short-lived GitHub App JWT without writing its private key or token to disk."""
    issued = int(time.time()) if now is None else int(now)
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64url(json.dumps({"iat": issued - 60, "exp": issued + 540, "iss": str(app_id)},
                                separators=(",", ":")).encode())
    message = f"{header}.{claims}".encode("ascii")
    try:
        signature = signer(message, private_key)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        raise RuntimeError("Could not create the GitHub App authentication token") from None
    return f"{header}.{claims}.{_b64url(signature)}"


def check_app_permissions(granted: dict) -> dict:
    missing, excessive, unverifiable = [], [], []
    for name, required in APP_REQUIRED.items():
        raw = granted.get(name, "none")
        actual = str(raw).lower()
        if isinstance(raw, str) and actual in LEVEL and LEVEL[actual] < LEVEL[required]:
            missing.append(f"{name}:{required}")
    for name, raw in sorted(granted.items()):
        actual = str(raw).lower()
        if name in APP_IMPLICIT and actual == APP_IMPLICIT[name]:
            continue
        required = APP_REQUIRED.get(name) or APP_OPTIONAL.get(name)
        if required is None:
            excessive.append(f"{name}:{actual}")
        elif not isinstance(raw, str):
            unverifiable.append(f"{name}:{raw}")
        elif actual not in LEVEL:
            unverifiable.append(f"{name}:{actual}")
        elif LEVEL[actual] > LEVEL[required]:
            excessive.append(f"{name}:{actual}")
    return {"type": "GitHub App", "missing": missing, "excessive": excessive,
            "unverifiable": unverifiable, "ok": not missing and not excessive and not unverifiable}


def check_oauth_scopes(scopes: list[str]) -> dict:
    granted = set(scopes)
    missing = sorted(OAUTH_REQUIRED - granted)
    excessive = sorted(granted - OAUTH_REQUIRED)
    return {"type": "classic token", "missing": missing, "excessive": excessive,
            "unverifiable": [], "ok": not missing and not excessive}


def _response_parts(output: str) -> tuple[dict, dict[str, str]]:
    """Split gh api --include output into response headers and JSON body."""
    match = re.search(r"\r?\n\r?\n", output)
    if not match:
        return {}, {}
    headers = {}
    for line in output[:match.start()].splitlines()[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    try:
        body = json.loads(output[match.end():])
    except (ValueError, TypeError):
        body = {}
    return headers, body if isinstance(body, dict) else {}


def _gh(args, env, run=None):
    """One gh call for the doctor, through github.run() so the account's rate-limit guard covers it. `run` is a test
    seam: a subprocess.run-like function that replaces the gh start; production never passes it."""
    if run is None:
        return github.run(args, env=env, check=False, timeout=20)
    argv = [github.gh_bin(), *args]
    return run(argv, capture_output=True, text=True, check=False, env=env, timeout=20)


def run_doctor(slug: str, *, run=None, printer=print, environ=None, signer=_sign_jwt) -> dict:
    """Check App installation grants or classic-token scopes using the configured gh executable.

    gh obtains credentials from its normal secret store or GH_TOKEN/GITHUB_TOKEN environment. Only
    response metadata is parsed; subprocess output and errors are never displayed or persisted.
    """
    source_env = os.environ if environ is None else environ
    app_id = source_env.get("PR_CHAIN_GITHUB_APP_ID")
    private_key = source_env.get("PR_CHAIN_GITHUB_APP_PRIVATE_KEY")
    app_env = None
    if app_id and private_key:
        try:
            app_env = {**source_env, "GH_TOKEN": app_jwt(app_id, private_key, signer=signer)}
        except RuntimeError:
            app_env = None
    result = None
    paused = ""  # GitHub's pause message when the account's budget stopped a read
    commands = [
        (["api", "--include", f"repos/{slug}/installation"], app_env or source_env),
        (["api", "--include", "user"], source_env),
    ]
    for index, (args, child_env) in enumerate(commands):
        try:
            proc = _gh(args, child_env, run)
        except (OSError, subprocess.TimeoutExpired):
            proc = None
        if proc is None or proc.returncode:
            if proc is not None and proc.returncode == github.EX_LIMITED:
                paused = proc.stderr
            continue
        headers, body = _response_parts(proc.stdout)
        grants = body.get("permissions")
        if index == 0 and isinstance(grants, dict):
            result = check_app_permissions(grants)
            break
        if index == 1 and "x-oauth-scopes" in headers:
            scopes = [part.strip() for part in headers["x-oauth-scopes"].split(",") if part.strip()]
            if scopes:
                result = check_oauth_scopes(scopes)
            else:
                result = {"type": "fine-grained token or App token", "missing": [], "excessive": [],
                          "unverifiable": ["GitHub does not expose this credential's granted permissions on the user endpoint"],
                          "ok": False}
            break
    if result is None:
        result = {"type": "unknown", "missing": [], "excessive": [],
                  "unverifiable": [paused or "Could not inspect GitHub permissions; check the gh login and repository access"],
                  "ok": False}
    lines = [f"Git permissions for {slug} ({result['type']}):"]
    lines.extend(f"missing: {item}" for item in result["missing"])
    lines.extend(f"excessive: {item}" for item in result["excessive"])
    lines.extend(f"cannot verify: {item}" for item in result["unverifiable"])
    if result["ok"]:
        lines.append("permissions match the minimum required set")
    result["lines"] = lines
    for line in lines:
        printer(line)
    return result
