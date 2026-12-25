"""App permissions use an in-memory JWT; neither the private key nor JWT appears in arguments or output."""
import base64
import importlib.util
import json
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
spec = importlib.util.spec_from_file_location("permissions", ROOT / "chain" / "permissions.py")
permissions = importlib.util.module_from_spec(spec)
sys.modules["permissions"] = permissions
spec.loader.exec_module(permissions)


key = "PRIVATE KEY FROM SECRET STORE"
signed = []
token = permissions.app_jwt("42", key, now=1000, signer=lambda payload, private: signed.append((payload, private)) or b"sig")
header, claims, signature = [base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)) for part in token.split(".")]
assert json.loads(header) == {"alg": "RS256", "typ": "JWT"}
assert json.loads(claims) == {"iat": 940, "exp": 1540, "iss": "42"}
assert signature == b"sig" and signed == [(".".join(token.split(".")[:2]).encode(), key)]

printed = []
calls = []
def fake_run(argv, **kwargs):
    calls.append((argv, kwargs))
    return SimpleNamespace(returncode=0, stdout="HTTP/2 200\r\ncontent-type: application/json\r\n\r\n"
                           '{"permissions":{"contents":"write","pull_requests":"write","issues":"write",'
                           '"checks":"read","metadata":"read"}}', stderr=key)

with patch.dict("os.environ", {"GH_TOKEN": "old-token", "PR_CHAIN_GITHUB_APP_ID": "42",
                               "PR_CHAIN_GITHUB_APP_PRIVATE_KEY": key}):
    result = permissions.run_doctor("org/repo", run=fake_run, printer=printed.append,
                                    signer=lambda payload, private: b"sig")
assert result["ok"], result
assert calls[0][0][-1] == "repos/org/repo/installation", calls
assert calls[0][1]["env"]["GH_TOKEN"] != "old-token", calls
assert key not in " ".join(calls[0][0]) + " ".join(printed)
assert "sig" not in " ".join(printed)
print("PASS")
