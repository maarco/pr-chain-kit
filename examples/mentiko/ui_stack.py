#!/usr/bin/env python3
"""ui_stack: run one mentiko worktree's web app on a scratch stack, signed in, so a UI reviewer can screenshot it.

  ui_stack.py up   --wt <worktree> --dir <outdir> [--python <py>]   start `next dev`, sign up a fixture user, print the URL
  ui_stack.py down --dir <outdir>                                   stop what `up` started and remove <outdir>

Isolation follows mentiko's own e2e global-setup: a throwaway MENTIKO_GLOBAL_ROOT, DATABASE_URL pointed at a temp
auth.db, its own HOME and ports. Every mentiko page needs a Better Auth session and the chain's screenshot helper cannot
sign in, so the printed URL is a loopback proxy that adds the fixture user's session cookie to every request.

node_modules is linked from the operator's main checkout (MENTIKO_CHECKOUT, default ~/dev/platform/mentiko).
ponytail: a PR that changes web/package.json dependencies runs against main's node_modules; install per worktree if that bites.
"""
import argparse
import http.cookies
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

WARM_UNTIL = 900  # seconds after `up` starts
FORBIDDEN = {3000, 3001, 3099, 3100, 8080}  # the operator's real mentiko stack and its e2e port


def free_port(start):
    for p in range(start, start + 200):
        if p in FORBIDDEN:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise SystemExit("no free port")


def wait_http(url, proc, log, secs):
    for _ in range(secs * 2):
        if proc.poll() is not None:
            raise SystemExit("next dev exited; tail of web.log:\n" + log.read_text()[-1500:])
        try:
            urllib.request.urlopen(url, timeout=5).read(1)
            return
        except urllib.error.HTTPError:
            return  # any HTTP answer means the server is up
        except OSError:
            time.sleep(0.5)
    raise SystemExit("next dev did not answer; tail of web.log:\n" + log.read_text()[-1500:])


def sign_up(base, origin):
    body = json.dumps({"name": "UI Review", "email": "ui-review@example.invalid",
                       "password": secrets.token_urlsafe(18)}).encode()
    req = urllib.request.Request(base + "/api/auth/sign-up/email", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Origin": origin})
    with urllib.request.urlopen(req, timeout=180) as r:
        jar = http.cookies.SimpleCookie()
        for h in r.headers.get_all("Set-Cookie") or []:
            jar.load(h)
    cookie = "; ".join(f"{k}={m.value}" for k, m in jar.items())
    if "session_token" not in cookie:
        raise SystemExit("sign-up returned no session cookie")
    return cookie


def proxy(listen, upstream, cookie):
    """Serve forever: a raw TCP pipe to next dev that edits only each request head. It adds the fixture session cookie
    and asks for one request per connection, so bodies, streams and websocket upgrades (dev HMR) pass through untouched."""
    def pipe(src, dst):
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def serve(client):
        head = b""
        while b"\r\n\r\n" not in head:
            data = client.recv(65536)
            if not data or len(head) > 1 << 20:
                client.close()
                return
            head += data
        head, rest = head.split(b"\r\n\r\n", 1)
        lines = head.split(b"\r\n")
        out, own, upgrade = [lines[0]], [], False
        for line in lines[1:]:
            name = line.split(b":", 1)[0].strip().lower()
            if name == b"cookie":
                own.append(line.split(b":", 1)[1].strip())
            elif name == b"connection":
                upgrade = b"upgrade" in line.lower()
                out.append(line)
            elif name not in (b"keep-alive", b"proxy-connection"):
                out.append(line)
        out.append(b"Cookie: " + b"; ".join(own + [cookie.encode()]))
        if not upgrade:
            out = [x for x in out if not x.lower().startswith(b"connection:")] + [b"Connection: close"]
        up_sock = socket.create_connection(("127.0.0.1", upstream))
        up_sock.sendall(b"\r\n".join(out) + b"\r\n\r\n" + rest)
        threading.Thread(target=pipe, args=(up_sock, client), daemon=True).start()
        pipe(client, up_sock)

    srv = socket.create_server(("127.0.0.1", listen))
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=serve, args=(conn,), daemon=True).start()


def up(a):
    try:
        start(a)
    except BaseException:
        down(a)
        raise


def start(a):
    started = time.time()
    wt, d = Path(a.wt).resolve(), Path(a.dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    (d / "wt").write_text(str(wt))
    web = wt / "web"
    main = Path(os.environ.get("MENTIKO_CHECKOUT", "~/dev/platform/mentiko")).expanduser()
    if not (web / "node_modules").exists():
        src = main / "web" / "node_modules"
        if not src.is_dir():
            raise SystemExit(f"no node_modules at {src}; set MENTIKO_CHECKOUT to a checkout with web deps installed")
        (web / "node_modules").symlink_to(src)
        (d / "linked-node-modules").write_text(str(web / "node_modules"))
    root, home = d / "global-root", d / "home"
    (root / "data").mkdir(parents=True, exist_ok=True)
    home.mkdir(exist_ok=True)
    port = free_port(3200)
    listen = free_port(port + 1)
    base, url = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{listen}"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MENTIKO_", "KOLLAB_", "PR_CHAIN_", "GH_", "GITHUB_", "BETTER_AUTH", "NEXT_PUBLIC_"))
           and k not in ("DATABASE_URL", "PORT", "APP_URL")}
    env.update(HOME=str(home), MENTIKO_GLOBAL_ROOT=str(root), DATABASE_URL=f"file:{root / 'data' / 'auth.db'}",
               PORT=str(port), BETTER_AUTH_SECRET=secrets.token_hex(32), INTERNAL_SERVICE_SECRET=secrets.token_hex(32),
               BETTER_AUTH_URL=url, NEXT_PUBLIC_APP_URL=url, APP_URL=url, MENTIKO_WEB_URL=url,
               DISABLE_RATE_LIMITING="true", NEXT_TELEMETRY_DISABLED="1", BROWSER="none",
               MENTIKO_DEV_KEEP_PAGES="1")  # keep compiled pages (web/next.config.ts); a mentiko without it ignores it
    # resolve node under the operator's HOME: version-manager shims (mise, asdf) stop working once HOME is the scratch one
    # mentiko pins its node in mise.toml and the linked native modules (better-sqlite3) are built for that version.
    # Ask in the main checkout: a fresh worktree's mise.toml is untrusted, so mise there falls back to the global node.
    node = None
    for cmd in (["mise", "exec", "--", "node"], ["node"]):
        try:
            node = subprocess.run(cmd + ["-p", "process.execPath"], cwd=main / "web", capture_output=True, text=True,
                                  check=True).stdout.strip().splitlines()[-1]
            break
        except (OSError, subprocess.CalledProcessError, IndexError):
            continue
    if not node:
        raise SystemExit("no node found (tried mise exec and PATH)")
    env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
    log = d / "web.log"
    web_proc = subprocess.Popen([node, str(web / "node_modules" / "next" / "dist" / "bin" / "next"), "dev", "--webpack", "-H", "127.0.0.1", "-p", str(port)], cwd=web, env=env,
                                stdout=log.open("w"), stderr=subprocess.STDOUT, start_new_session=True)
    (d / "web.pid").write_text(str(web_proc.pid))
    wait_http(base + "/login", web_proc, log, 600)
    cookie = sign_up(base, url)
    px = subprocess.Popen([a.python, "-I", __file__, "_proxy", str(listen), str(port)], env={**env, "UI_STACK_COOKIE": cookie},
                          stdout=(d / "proxy.log").open("w"), stderr=subprocess.STDOUT, start_new_session=True)
    (d / "proxy.pid").write_text(str(px.pid))
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", listen), timeout=1).close()
            break
        except OSError:
            if px.poll() is not None:
                raise SystemExit("proxy exited; " + (d / "proxy.log").read_text()[-800:])
            time.sleep(0.1)
    # `next dev` compiles a route on its first visit, often past the screenshot helper's 30 s page timeout. Compile the
    # main routes and every page this PR changes before the URL is handed out.
    # The chain allows `up` 1200 s; stop warming at WARM_UNTIL so a PR touching many pages still gets its URL.
    warm = d / "warm.log"
    for path in dict.fromkeys([*changed_routes(wt), "/", "/chains", "/agents", "/runs"]):
        if time.time() - started > WARM_UNTIL:
            with warm.open("a") as f:
                f.write(f"{path} skipped: warm-up budget spent\n")
            continue
        t = time.time()
        try:
            urllib.request.urlopen(url + path, timeout=300).read()
            result = "200"
        except urllib.error.HTTPError as e:
            result = str(e.code)
        except OSError as e:
            if px.poll() is not None:
                raise SystemExit("proxy exited; " + (d / "proxy.log").read_text()[-800:])
            result = type(e).__name__
        with warm.open("a") as f:
            f.write(f"{path} {result} {time.time() - t:.1f}s\n")
    print(url)


def changed_routes(wt):
    """Static page routes (web/app/**/page.tsx, route groups dropped) this branch changes against origin/main."""
    try:
        base = subprocess.run(["git", "-C", str(wt), "merge-base", "HEAD", "origin/main"], capture_output=True,
                              text=True, check=True).stdout.strip()
        files = subprocess.run(["git", "-C", str(wt), "diff", "--name-only", base, "HEAD"], capture_output=True,
                               text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        return []
    routes = []
    for f in files:
        parts = Path(f).parts
        if parts[:2] != ("web", "app") or parts[-1] != "page.tsx" or any(p.startswith("[") for p in parts):
            continue
        routes.append("/" + "/".join(p for p in parts[2:-1] if not p.startswith("(")))
    return routes


def down(a):
    d = Path(a.dir).resolve()
    for name in ("proxy.pid", "web.pid"):
        try:
            pid = int((d / name).read_text())
            os.killpg(pid, signal.SIGTERM)
            for _ in range(50):
                os.killpg(pid, 0)
                time.sleep(0.1)
            os.killpg(pid, signal.SIGKILL)
        except (OSError, ValueError):
            pass
    # the app starts helpers that leave its process group (lib/pty-manager.mjs detaches): stop whatever runs from this worktree
    try:
        wt = (d / "wt").read_text().rstrip("/") + "/"
        rows = subprocess.run(
            ["ps", "-axww", "-o", "pid=,args="], capture_output=True, text=True, check=False
        ).stdout.splitlines()
        for row in rows:
            pid, _, args = row.strip().partition(" ")
            if wt in args and int(pid) != os.getpid():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    pass
    except (OSError, ValueError):
        pass
    link = d / "linked-node-modules"
    if link.exists():
        p = Path(link.read_text())
        if p.is_symlink():
            p.unlink()
    shutil.rmtree(d, ignore_errors=True)


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "_proxy":
        proxy(int(sys.argv[2]), int(sys.argv[3]), os.environ["UI_STACK_COOKIE"])
        return
    ap = argparse.ArgumentParser()
    subs = ap.add_subparsers(dest="command", required=True)
    for name in ("up", "down"):
        p = subs.add_parser(name)
        p.add_argument("--dir", required=True)
        if name == "up":
            p.add_argument("--wt", required=True)
            p.add_argument("--python", default=sys.executable)
    a = ap.parse_args()
    {"up": up, "down": down}[a.command](a)


if __name__ == "__main__":
    main()
