"""P0-07: SSRF guard resolves DNS, blocks private targets and pins IPs."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from polyopus.platform.errors import AppError
from polyopus.platform.security import egress


def test_literal_private_and_metadata_rejected() -> None:
    for url in (
        "http://10.0.0.5/hook",
        "http://192.168.1.10/hook",
        "http://172.16.0.1/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://[fe80::1]/hook",
        "http://[fd00::1]/hook",
    ):
        with pytest.raises(AppError) as exc:
            egress.validate_url(url, dev=True)
        assert exc.value.normalized_code() == "VALIDATION_FAILED"


def test_loopback_only_allowed_in_dev() -> None:
    assert egress.validate_url("http://127.0.0.1:9000/hook", dev=True) == (
        "http://127.0.0.1:9000/hook"
    )
    with pytest.raises(AppError):
        egress.validate_url("http://127.0.0.1:9000/hook", dev=False)
    with pytest.raises(AppError):
        egress.validate_url("http://localhost:9000/hook", dev=False)


def test_production_requires_https() -> None:
    with pytest.raises(AppError):
        egress.validate_url("http://example.com/hook", dev=False)
    assert egress.validate_url("https://example.com/hook", dev=False)


def test_hostname_resolving_to_private_ip_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_getaddrinfo(host: str, port: int, *args: object, **kwargs: object):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(AppError) as exc:
        egress.validate_url("http://internal.example/hook", dev=True)
    assert exc.value.normalized_code() == "VALIDATION_FAILED"


def test_pinned_request_does_not_follow_redirects() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        status, _ = egress.pinned_http_request(
            "POST", f"http://127.0.0.1:{port}/hook", body=b"{}",
        )
        assert status == 302
    finally:
        server.shutdown()
        server.server_close()
