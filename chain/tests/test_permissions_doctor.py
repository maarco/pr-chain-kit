"""The Git permissions doctor reports missing/excess grants and never emits credential material."""
import importlib.util
import pathlib
import sys
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
spec = importlib.util.spec_from_file_location("permissions", ROOT / "chain" / "permissions.py")
permissions = importlib.util.module_from_spec(spec)
sys.modules["permissions"] = permissions
spec.loader.exec_module(permissions)


app = permissions.check_app_permissions({"contents": "read", "pull_requests": "write", "issues": "write",
                                         "checks": "read", "metadata": "read", "administration": "write"})
assert app["missing"] == ["contents:write"], app
assert app["excessive"] == ["administration:write"], app
assert not app["ok"], app

unknown_level = permissions.check_app_permissions({"contents": "write", "pull_requests": "write",
                                                  "issues": "write", "checks": "read",
                                                  "workflows": "banana"})
assert unknown_level["unverifiable"] == ["workflows:banana"], unknown_level
assert not unknown_level["ok"], unknown_level

null_level = permissions.check_app_permissions({"contents": "write", "pull_requests": "write",
                                               "issues": "write", "checks": "read",
                                               "workflows": None})
assert null_level["unverifiable"] == ["workflows:None"], null_level
assert not null_level["ok"], null_level

scopes = permissions.check_oauth_scopes(["repo", "workflow", "admin:org"])
assert scopes["missing"] == [], scopes
assert scopes["excessive"] == ["admin:org"], scopes

secret = "ghp_do_not_print_this"
calls = []
def fake_run(argv, **kwargs):
    calls.append((argv, kwargs))
    return SimpleNamespace(returncode=0, stdout="HTTP/2 200\r\ncontent-type: application/json\r\n\r\n"
                           '{"permissions":{"contents":"write","pull_requests":"write","issues":"write",'
                           '"checks":"read","commit_statuses":"read","workflows":"write","metadata":"read"}}',
                           stderr=f"Authorization: Bearer {secret}")

result = permissions.run_doctor("org/repo", run=fake_run, printer=lambda line: print(line))
assert result["ok"], result
assert "authorization" not in " ".join(line.lower() for line in result["lines"]), result
assert secret not in " ".join(result["lines"]), result
assert calls and "repos/org/repo/installation" in calls[0][0], calls
assert "gh api" in " ".join(calls[0][0]), calls
print("PASS")
