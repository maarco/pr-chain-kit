"""Small HTTPS CONNECT proxy for opt-in container egress profiles."""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import select
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


class EgressDenied(ValueError):
    """A destination does not satisfy the configured egress policy."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def normalize_host(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 253:
        raise EgressDenied("invalid-host")
    try:
        host = value.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise EgressDenied("invalid-host") from exc
    if not host or len(host) > 253:
        raise EgressDenied("invalid-host")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    labels = host.split(".")
    if (len(labels) < 2 or host.endswith((".local", ".localhost", ".internal"))
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
        raise EgressDenied("invalid-host")
    return host


def _public_address(value: str) -> bool:
    address = ipaddress.ip_address(value.split("%", 1)[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if isinstance(address, ipaddress.IPv6Address) and any(
        address in ipaddress.ip_network(prefix) for prefix in ("64:ff9b::/96", "2002::/16", "2001::/32")
    ):
        return False
    return (address.is_global and not address.is_private and not address.is_loopback and not address.is_link_local
            and not address.is_reserved and not address.is_multicast and not address.is_unspecified)


def authorize_destination(host: str, port: int, allowlist, *, resolver=socket.getaddrinfo):
    """Resolve once, then return only checked addresses to avoid a second DNS lookup at connect time."""
    normalized = normalize_host(host)
    allowed = {normalize_host(item) for item in allowlist}
    if normalized not in allowed:
        raise EgressDenied("host-not-allowlisted")
    if port != 443:
        raise EgressDenied("port-not-allowed")
    if normalized in {"metadata.google.internal", "metadata.azure.internal"}:
        raise EgressDenied("cloud-metadata")
    try:
        addresses = resolver(normalized, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise EgressDenied("dns-failed") from exc
    if not addresses:
        raise EgressDenied("dns-empty")
    for address in addresses:
        try:
            public = _public_address(address[4][0])
        except ValueError as exc:
            raise EgressDenied("invalid-resolved-address") from exc
        if not public:
            raise EgressDenied("non-public-address")
    return addresses


class EgressProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, allowlist, *, resolver=socket.getaddrinfo, log_stream=None):
        self.allowlist = tuple(allowlist)
        self.resolver = resolver
        self.log_stream = log_stream or sys.stdout
        self.log_lock = threading.Lock()
        self.blocked_log_count = 0
        super().__init__(server_address, EgressProxyHandler)

    def log_blocked(self, host: str, port: int, reason: str) -> None:
        with self.log_lock:
            if self.blocked_log_count >= 1000:
                if self.blocked_log_count == 1000:
                    print(json.dumps({"event": "blocked-egress-log-limit", "limit": 1000}),
                          file=self.log_stream, flush=True)
                    self.blocked_log_count = 1001
                return
            print(json.dumps({"event": "blocked-egress", "host": host, "port": port,
                              "reason": reason}, sort_keys=True), file=self.log_stream, flush=True)
            self.blocked_log_count += 1


class EgressProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format, *_args):
        return

    def _blocked(self, host: str, port: int, reason: str, status: int = 403):
        try:
            safe_host = normalize_host(host)
        except EgressDenied:
            safe_host = "invalid"
        self.server.log_blocked(safe_host, port, reason)
        self.close_connection = True
        self.send_response(status, "Forbidden" if status == 403 else "Bad Gateway")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_CONNECT(self):
        self.close_connection = True
        host, port = "", 443
        try:
            target = urlsplit(f"//{self.path}")
            host, port = target.hostname, target.port
            if not host or port is None or target.path or target.query or target.fragment:
                raise EgressDenied("invalid-destination")
            addresses = authorize_destination(host, port, self.server.allowlist, resolver=self.server.resolver)
        except (EgressDenied, ValueError) as exc:
            self._blocked(host or "", port or 443,
                          exc.reason if isinstance(exc, EgressDenied) else "invalid-destination")
            return
        upstream = None
        for family, socktype, proto, _canonname, sockaddr in addresses:
            candidate = socket.socket(family, socktype, proto)
            candidate.settimeout(10)
            try:
                candidate.connect(sockaddr)
            except OSError:
                candidate.close()
                continue
            upstream = candidate
            break
        if upstream is None:
            self._blocked(host, port, "connection-failed", 502)
            return
        try:
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.connection.settimeout(30)
            upstream.settimeout(30)
            self._tunnel(upstream)
        except OSError:
            return
        finally:
            upstream.close()

    def _tunnel(self, upstream):
        sockets = (self.connection, upstream)
        while True:
            try:
                readable, _, exceptional = select.select(sockets, (), sockets, 60)
            except InterruptedError:
                continue
            if exceptional:
                return
            if not readable:
                continue
            for source in readable:
                data = source.recv(64 * 1024)
                if not data:
                    return
                destination = upstream if source is self.connection else self.connection
                destination.sendall(data)

    def _unsupported(self):
        host = self.headers.get("Host", "")
        self._blocked(host, 443, "connect-method-required")

    do_GET = _unsupported
    do_POST = _unsupported
    do_PUT = _unsupported
    do_PATCH = _unsupported
    do_DELETE = _unsupported
    do_HEAD = _unsupported
    do_OPTIONS = _unsupported


def make_server(host, port, allowlist, *, resolver=socket.getaddrinfo, log_stream=None):
    return EgressProxyServer((host, port), allowlist, resolver=resolver, log_stream=log_stream)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=3128)
    parser.add_argument("--allow-host", action="append", default=[])
    args = parser.parse_args(argv)
    server = make_server(args.listen, args.port, args.allow_host)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
