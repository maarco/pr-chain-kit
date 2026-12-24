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


TLS_RECORD_LIMIT = 16384  # largest TLS plaintext record (RFC 8446 section 5.1)
CLIENT_HELLO_TIMEOUT = 10  # seconds a client has to send its first TLS record after the 200


class _Cursor:
    """Bounds-checked reader for the ClientHello walk; a short read raises ValueError."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise ValueError("truncated TLS record")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def uint(self, size: int) -> int:
        return int.from_bytes(self.take(size), "big")

    def vector(self, size: int) -> bytes:
        return self.take(self.uint(size))

    def done(self) -> bool:
        return self.pos >= len(self.data)


def _recv_exact(sock, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))  # never reads past the record, so the tunnel still gets the rest
        if not chunk:
            raise ValueError("client closed inside its TLS record")
        data += chunk
    return data


def read_client_hello(sock) -> bytes:
    """Return the client's first TLS record exactly as sent; ValueError when it is not a handshake record."""
    header = _recv_exact(sock, 5)
    length = int.from_bytes(header[3:5], "big")
    if header[:2] != b"\x16\x03" or not 0 < length <= TLS_RECORD_LIMIT:
        raise ValueError("not a TLS handshake record")
    return header + _recv_exact(sock, length)


def client_hello_sni(record: bytes) -> str | None:
    """Return the one host name in a ClientHello record, or None when it has no server_name extension.

    ValueError for anything else: a non-ClientHello, truncated or malformed bytes, two host names, or an
    Encrypted ClientHello extension (the real server name is hidden inside it).
    """
    cursor = _Cursor(record)
    header = cursor.take(5)
    if header[:2] != b"\x16\x03" or int.from_bytes(header[3:5], "big") != len(record) - 5:
        raise ValueError("not a TLS handshake record")
    handshake = _Cursor(cursor.take(len(record) - 5))
    if handshake.uint(1) != 0x01:
        raise ValueError("not a ClientHello")
    hello = _Cursor(handshake.vector(3))
    hello.take(34)  # legacy_version and random
    hello.vector(1)  # legacy_session_id
    hello.vector(2)  # cipher_suites
    hello.vector(1)  # legacy_compression_methods
    if hello.done():
        return None
    extensions = _Cursor(hello.vector(2))
    server_name = None
    seen = False
    while not extensions.done():
        ext_type = extensions.uint(2)
        body = _Cursor(extensions.vector(2))
        if ext_type == 0xFE0D:
            raise ValueError("encrypted client hello")
        if ext_type != 0x0000:
            continue
        if seen:
            raise ValueError("duplicate server_name extension")
        seen = True
        names = _Cursor(body.vector(2))
        hosts = []
        while not names.done():
            name_type = names.uint(1)
            name = names.vector(2)
            if name_type == 0x00:
                hosts.append(name)
        if len(hosts) > 1:
            raise ValueError("more than one host_name")
        server_name = hosts[0].decode("ascii") if hosts else None
    return server_name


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
            connect_host = normalize_host(host)
            self.send_response(200, "Connection Established")
            self.end_headers()
            # ponytail: a ClientHello sent in the same packet as CONNECT stays in rfile and times out (denied); TLS clients wait for the 200.
            self.connection.settimeout(CLIENT_HELLO_TIMEOUT)
            try:
                record = read_client_hello(self.connection)
                server_name = client_hello_sni(record)
            except (OSError, ValueError):
                self.server.log_blocked(connect_host, port, "client-hello-invalid")
                return
            if server_name is None:
                self.server.log_blocked(connect_host, port, "sni-missing")
                return
            if server_name.lower() != connect_host:
                self.server.log_blocked(connect_host, port, "sni-mismatch")
                return
            self.connection.settimeout(30)
            upstream.settimeout(30)
            upstream.sendall(record)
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
