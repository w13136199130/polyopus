"""Local egress allowlist proxy for plugin sandbox."""

from __future__ import annotations

import fnmatch
import socket
import socketserver
import threading
from http.server import BaseHTTPRequestHandler

from polyopus.platform.security import egress

# ---- local egress allowlist proxy --------------------------------------------


class _EgressProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    allowlist: tuple[str, ...] = ()


class _EgressProxyHandler(BaseHTTPRequestHandler):
    server: _EgressProxyServer

    def log_message(self, *args: object) -> None:
        return

    def _allowed(self, host: str) -> bool:
        clean = (host or "").lower().rstrip(".")
        if not clean:
            return False
        return any(
            fnmatch.fnmatch(clean, pattern.lower().rstrip("."))
            for pattern in self.server.allowlist
        )

    def _deny(self, host: str, reason: str) -> None:
        body = f"egress blocked: {reason} ({host[:120]})".encode()
        self.send_response(403)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_CONNECT(self) -> None:  # noqa: N802
        host_port = self.path.split("/", 1)[0]
        host, _, port_raw = host_port.rpartition(":")
        if not host:
            host, port_raw = host_port, "443"
        try:
            port = int(port_raw)
        except ValueError:
            port = 443
        if not self._allowed(host):
            self._deny(host, "host_not_in_allowlist")
            return
        try:
            target = egress.resolve_pinned(
                f"https://{host}:{port}", dev=False, require_https=True,
            )
            upstream = socket.create_connection(
                (target.ip, target.port), timeout=10,
            )
        except Exception as exc:  # noqa: BLE001 - proxy denies with 403/502
            self._deny(host, f"blocked:{type(exc).__name__}")
            return
        self.send_response(200, "Connection Established")
        self.end_headers()
        client = self.connection

        def relay(source: socket.socket, sink: socket.socket) -> None:
            try:
                while True:
                    data = source.recv(65536)
                    if not data:
                        break
                    sink.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    sink.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        t1 = threading.Thread(target=relay, args=(client, upstream), daemon=True)
        t2 = threading.Thread(target=relay, args=(upstream, client), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        upstream.close()

    def _forward(self) -> None:
        parsed = self.path if self.path.startswith("http") else ""
        if not parsed:
            self._deny(self.headers.get("Host", ""), "absolute_url_required")
            return
        from urllib.parse import urlsplit

        parts = urlsplit(parsed)
        host = parts.hostname or ""
        if not self._allowed(host):
            self._deny(host, "host_not_in_allowlist")
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(min(length, 4_000_000)) if length > 0 else None
        headers = {
            key: value for key, value in self.headers.items()
            if key.lower() not in ("proxy-connection", "host", "content-length")
        }
        try:
            response = egress.pinned_http_request(
                self.command, parsed, body=body, headers=headers,
                timeout=20, max_bytes=16 * 1024 * 1024,
                dev=False, require_https=False,
            )
        except Exception as exc:  # noqa: BLE001 - report egress denial
            self._deny(host, f"blocked:{type(exc).__name__}")
            return
        self.send_response(response.status)
        for key, value in response.headers.items():
            if key.lower() in ("transfer-encoding", "connection", "content-length"):
                continue
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        self.wfile.write(response.body)

    do_GET = _forward
    do_POST = _forward
    do_PUT = _forward
    do_PATCH = _forward
    do_DELETE = _forward


class EgressProxy:
    """Local HTTP proxy bound to loopback with per-plugin host allowlist."""

    def __init__(self, allowlist: tuple[str, ...]) -> None:
        self.server = _EgressProxyServer(("127.0.0.1", 0), _EgressProxyHandler)
        self.server.allowlist = tuple(allowlist)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="plugin-egress-proxy",
            daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        try:
            self.server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.server.server_close()
        except Exception:  # noqa: BLE001
            pass


def _proxy_env(proxy: EgressProxy | None) -> dict[str, str]:
    if proxy is None:
        return {}
    return {
        "HTTP_PROXY": proxy.url,
        "HTTPS_PROXY": proxy.url,
        "ALL_PROXY": proxy.url,
        "http_proxy": proxy.url,
        "https_proxy": proxy.url,
        "all_proxy": proxy.url,
        "NO_PROXY": "",
        "no_proxy": "",
    }
