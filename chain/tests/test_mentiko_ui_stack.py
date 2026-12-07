"""examples/mentiko/ui_stack.py: which page routes it warms, and that its proxy adds the session cookie and passes the
rest of each request and response through."""

import http.server
import importlib.util
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

_root = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "mus", _root / "examples/mentiko/ui_stack.py"
)
us = importlib.util.module_from_spec(spec)
spec.loader.exec_module(us)
fails = []


def check(n, got, want):
    ok = got == want
    print(
        ("ok   " if ok else "FAIL ")
        + n
        + ("" if ok else f": got {got!r}, want {want!r}")
    )
    (ok or fails.append(n))


# changed_routes: page.tsx files changed since origin/main, route groups dropped, dynamic segments skipped
d = pathlib.Path(tempfile.mkdtemp(prefix="mentiko-stack-"))


def git(*args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=d,
        check=True,
        capture_output=True,
    )
git("init", "-q")
(d / "README").write_text("x")
git("add", "-A")
git("commit", "-qm", "base")
git("update-ref", "refs/remotes/origin/main", "HEAD")
for f in (
    "web/app/(workflows)/schedules/page.tsx",
    "web/app/dashboard/metrics/page.tsx",
    "web/app/runs/[id]/page.tsx",
    "web/app/page.tsx",
    "web/components/x.tsx",
    "app/other/page.tsx",
):
    (d / f).parent.mkdir(parents=True, exist_ok=True)
    (d / f).write_text("export default 1\n")
git("add", "-A")
git("commit", "-qm", "pr")
check(
    "changed page routes",
    sorted(us.changed_routes(d)),
    ["/", "/dashboard/metrics", "/schedules"],
)
check(
    "no origin/main: no routes, no crash",
    us.changed_routes(pathlib.Path(tempfile.mkdtemp())),
    [],
)

# proxy: the fixture cookie joins the browser's own cookies; method, path, body and status pass through
seen = {}


class Up(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        seen.update(
            path=self.path,
            cookie=self.headers.get("Cookie"),
            body=self.rfile.read(int(self.headers["Content-Length"])),
        )
        body = b"x" * 200000  # bigger than one recv
        self.send_response(201)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
threading.Thread(target=upstream.serve_forever, daemon=True).start()
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    listen = s.getsockname()[1]
threading.Thread(
    target=us.proxy,
    args=(listen, upstream.server_address[1], "better-auth.session_token=abc"),
    daemon=True,
).start()
for _ in range(50):
    try:
        socket.create_connection(("127.0.0.1", listen), timeout=1).close()
        break
    except OSError:
        time.sleep(0.05)
req = urllib.request.Request(
    f"http://127.0.0.1:{listen}/api/x?y=1",
    data=b"payload",
    method="POST",
    headers={"Cookie": "theme=dark"},
)
with urllib.request.urlopen(req, timeout=10) as r:
    check("status passes through", r.status, 201)
    check("whole body passes through", len(r.read()), 200000)
check("path passes through", seen.get("path"), "/api/x?y=1")
check("request body passes through", seen.get("body"), b"payload")
check(
    "fixture cookie added after the browser's own",
    seen.get("cookie"),
    "theme=dark; better-auth.session_token=abc",
)
req = urllib.request.Request(f"http://127.0.0.1:{listen}/", data=b"", method="POST")
urllib.request.urlopen(req, timeout=10).read()
check(
    "no browser cookie: fixture cookie alone",
    seen.get("cookie"),
    "better-auth.session_token=abc",
)
upstream.shutdown()
# down: a helper that left the stack's process group but runs from the worktree is stopped too
wt = pathlib.Path(tempfile.mkdtemp(prefix="mentiko-wt-"))
sd = pathlib.Path(tempfile.mkdtemp(prefix="mentiko-dir-"))
(sd / "wt").write_text(str(wt))
helper = subprocess.Popen(
    [
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        str(wt / "lib/pty-manager.mjs"),
    ],
    start_new_session=True,
)
other = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)", str(wt) + "-sibling/x"],
    start_new_session=True,
)
us.down(type("A", (), {"dir": str(sd)})())
check("detached worktree helper stopped", helper.wait(timeout=5) is not None, True)
check("a sibling path is left alone", other.poll(), None)
check("stack dir removed", sd.exists(), False)
other.kill()
print("FAILED: " + ", ".join(fails) if fails else "all passed")
sys.exit(1 if fails else 0)
