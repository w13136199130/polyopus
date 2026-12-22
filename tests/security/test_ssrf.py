"""P0-07 / LV1-04: SSRF guard resolves DNS, blocks private targets and pins IPs."""

from __future__ import annotations

import json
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
    # HTTPS satisfies the production scheme rule; loopback must still be
    # blocked by the IP policy (not merely by requiring TLS).
    with pytest.raises(AppError) as exc:
        egress.validate_url("https://127.0.0.1:9000/hook", dev=False)
    assert exc.value.details["reason"] == "private_target_blocked"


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


def test_dns_rebinding_resolves_once_and_pins_validated_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def rebinding_getaddrinfo(
        host: str, port: int, *args: object, **kwargs: object,
    ):
        nonlocal calls
        calls += 1
        ip = "93.184.216.34" if calls == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)
    target = egress.resolve_pinned(
        "http://rebind.example/hook", dev=False, require_https=False,
    )
    assert target.ip == "93.184.216.34"
    assert calls == 1


def test_dns_mixed_public_and_private_answers_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mixed_getaddrinfo(host: str, port: int, *args: object, **kwargs: object):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", mixed_getaddrinfo)
    with pytest.raises(AppError) as exc:
        egress.resolve_pinned("https://mixed.example/hook", dev=False)
    assert exc.value.details["reason"] == "private_target_blocked"


def test_pinned_request_does_not_follow_redirects() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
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
        response = egress.pinned_http_request(
            "POST", f"http://127.0.0.1:{port}/hook", body=b"{}", dev=True,
        )
        assert response.status == 302
        assert response.headers.get("location", "").startswith("http://169.254")
    finally:
        server.shutdown()
        server.server_close()


def test_pinned_request_bodies_headers_limits_and_streaming() -> None:
    class EchoHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b""
            payload = {
                "received": raw.decode("utf-8"),
                "contentType": self.headers.get("Content-Type", ""),
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Test-Header", "yes")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), EchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}/echo"
        json_response = egress.pinned_http_request(
            "POST", url, json_body={"hello": "世界"}, dev=True,
        )
        assert json_response.status == 201
        assert json_response.headers["x-test-header"] == "yes"
        assert json_response.truncated is False
        decoded = json.loads(json_response.body)
        assert decoded["contentType"] == "application/json"
        assert json.loads(decoded["received"]) == {"hello": "世界"}

        form_response = egress.pinned_http_request(
            "POST", url, form_body={"grant_type": "refresh_token", "x": "1"},
            dev=True,
        )
        decoded_form = json.loads(form_response.body)
        assert decoded_form["contentType"] == "application/x-www-form-urlencoded"
        assert "grant_type=refresh_token" in decoded_form["received"]

        truncated = egress.pinned_http_request(
            "POST", url, json_body={}, dev=True, max_bytes=10,
        )
        assert truncated.truncated is True
        assert len(truncated.body) == 10

        with egress.pinned_http_stream(
            "POST", url, json_body={"stream": True}, dev=True,
        ) as stream:
            assert stream.status == 201
            chunks = list(stream.iter_bytes(chunk_size=7))
        assert len(chunks) > 1
        streamed = json.loads(b"".join(chunks))
        assert json.loads(streamed["received"]) == {"stream": True}
    finally:
        server.shutdown()
        server.server_close()
