"""A GitHub on localhost for the tests of the gateway service (#744): a small REST API, a fake `gh` that passes each command
on to it, and a throwaway computer with the kit configured. The real GitHub, the real HOME and the internet are never used."""
import json
import os
import pathlib
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "chain"), str(ROOT / "chain" / "tests")]
import fixture_config

REPO, SHA, TOKEN = "example-org/example-repo", "a" * 40, "ghp_" + "S" * 36
GH = """#!{python} -IS
import json, os, socket, sys
a = sys.argv[1:]
if a[:2] == ["auth", "token"]: print(os.environ.get("GH_TOKEN", "")); sys.exit()
if a[:2] == ["api", "user"]: print("chainbot"); sys.exit()
f = socket.create_connection(("127.0.0.1", int(os.environ["FAKE_GITHUB"]))).makefile("rw")
f.write(json.dumps(dict(args=a, stdin=sys.stdin.read() if "--input" in a else "")) + "\\n"); f.flush()
answer = json.loads(f.readline())
sys.stdout.write(answer["out"]); sys.stderr.write(answer["err"]); sys.exit(answer["rc"])
"""


def _row(number, **more):
    return {"number": number, "title": f"Title {number}", "state": "open", "user": {"login": "owner"}, "labels": [{"name": "bug"}],
            "assignees": [], "body": f"Body of {number}", "created_at": "2026-12-01T00:00:00Z", "updated_at": "2026-12-02T00:00:00Z",
            "comments": 1, **more}


class FakeGitHub(socketserver.ThreadingTCPServer):
    """Issue 7 and pull request 8 of REPO. `calls` holds every command it got; `answer_next` replaces its next answer."""
    allow_reuse_address = daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.calls, self.answer_next, self.work = [], [], 0.0  # work: seconds an answer takes
        self.comments = {7: [{"id": 1, "user": {"login": "owner"}, "body": "First", "created_at": "2026-12-02T00:00:00Z"}], 8: []}
        head = {"ref": "fix", "sha": SHA, "repo": {"full_name": REPO}}
        pull = _row(8, head=head, base={"ref": "main", "repo": {"full_name": REPO}}, mergeable_state="clean")
        self.pages = {
            "issues/7": _row(7), "issues/8": _row(8, pull_request={}), "pulls/8": pull,
            "issues": [_row(7), _row(8, pull_request={})], "pulls": [pull],
            "pulls/8/files": [{"filename": "a.py", "additions": 3, "deletions": 1, "patch": "@@"}],
            "pulls/8/comments": [{"id": 5, "user": {"login": "owner"}, "body": "Why?", "path": "a.py", "line": 2}],
            f"commits/{SHA}/check-runs": {"total_count": 1, "check_runs": [{"name": "ci/tests", "status": "completed",
                                                                          "conclusion": "success", "id": 1}]},
            f"commits/{SHA}/status": {"total_count": 0, "statuses": []}}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def rest(self, method, path, body):
        """(status, answer) of one request."""
        path = path.split("?")[0]
        if not path.startswith(f"repos/{REPO}/"):
            return 404, {"message": "Not Found"}
        path = path.removeprefix(f"repos/{REPO}/")
        number = int(path.split("/")[1]) if path.split("/")[1:2] and path.split("/")[1].isdigit() else None
        if path == f"issues/{number}/comments" and number in self.comments:
            if method == "POST":
                self.comments[number].append({"id": 90 + len(self.comments[number]), "user": {"login": "chainbot"}, **body})
                return 201, {**self.comments[number][-1], "html_url": f"https://github.com/{REPO}/issues/{number}#issuecomment-9"}
            return 200, self.comments[number]
        if path == f"issues/{number}/labels" and method == "POST":
            return 200, [{"name": "bug"}, *({"name": name} for name in body["labels"])]
        return (200, self.pages[path]) if method == "GET" and path in self.pages else (404, {"message": "Not Found"})


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        call = json.loads(self.rfile.readline())
        self.server.calls.append(call)
        a = call["args"]
        time.sleep(self.server.work)
        if self.server.answer_next:
            answer = self.server.answer_next.pop(0)
        else:
            method = a[a.index("-X") + 1] if "-X" in a else "GET"
            path = next((x for x in a if x.startswith("repos/")), "")
            status, data = self.server.rest(method, path, json.loads(call["stdin"] or "null"))
            head = f"HTTP/2.0 {status} X\r\nContent-Type: application/json\r\n\r\n" if "-i" in a else ""
            answer = {"rc": int(status >= 400), "out": head + json.dumps(data),
                      "err": f"gh: {data['message']} (HTTP {status})\n" if status >= 400 else ""}
        self.wfile.write((json.dumps(answer) + "\n").encode())


class Host:
    """One computer: the kit configured in a throwaway HOME, the fake `gh` first on PATH, and the gateway's commands. The
    folder has a short name, because the path of a Unix socket has at most about 100 characters."""

    def __init__(self, github, tuning=None, **gateway):
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="g744-", dir="/tmp")).resolve()
        self.sock = self.home / "s" / "gateway" / "sock"
        gh = self.home / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(GH.format(python=sys.executable))
        gh.chmod(0o755)
        settings = json.loads((ROOT / "chain/tests/test-settings.json").read_text())
        settings["gateway"] = gateway
        settings["tuning"].update(tuning or {})
        (self.home / "backups" / "pr-chain").mkdir(parents=True)  # the chain's work folder
        # nothing of the computer the test runs on: no HOME, no token, no gh folder
        self.agent_env = {"PATH": os.pathsep.join([str(gh.parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]), "HOME": str(self.home)}
        self.env = {**self.agent_env, "PR_CHAIN_STATE_DIR": str(self.home / "s"), "PR_CHAIN_CONFIG": fixture_config.make(settings),
                    "GH_TOKEN": TOKEN, "FAKE_GITHUB": str(github.server_address[1])}

    def run(self, script, *args, **env):
        return subprocess.run([sys.executable, "-B", str(ROOT / "bin" / script), *args], env={**self.env, **env}, cwd=self.home,
                              capture_output=True, text=True, timeout=100, check=False)

    def gateway(self, *args, **env):
        return self.run("pr-chain-gateway", *args, **env)

    def connect(self, request):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(60)
        s.connect(str(self.sock))
        s.sendall((request if isinstance(request, bytes) else json.dumps(request).encode()) + b"\n")
        return s

    def ask(self, tool, agent="reviewer", only=None, **args):
        """What the service answers an agent that talks to the socket itself, without the MCP server."""
        with self.connect({"agent": agent, "only": only, "tool": tool, "args": args}) as s:
            return json.loads(s.makefile("rb").readline())

    def log(self):
        return (self.sock.parent / "log").read_text()

    def close(self):
        self.gateway("stop")
        shutil.rmtree(self.home, ignore_errors=True)
