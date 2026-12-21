"""LV1-02: security headers, Origin/CSRF checks and global API rate limits."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.api.middleware.rate_limit import is_rate_limit_exempt
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "security-pw"


def _make_client(
    tmp_path: Path, *, rate_limit: int = 600,
) -> tuple[TestClient, Path]:
    db = tmp_path / "security-middleware.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="security-middleware-secret",
        embedded_worker=False,
        api_rate_limit_per_minute=rate_limit,
        api_rate_limit_window_seconds=60,
    )
    return TestClient(create_app(settings)), db


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    client, db = _make_client(tmp_path)
    with client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, db


def _login(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    })
    assert response.status_code == 200, response.text


def test_security_headers_present_on_api_and_health(
    env: tuple[TestClient, Path],
) -> None:
    client, _ = env
    for path in ("/healthz", "/api/v1/auth/me"):
        response = client.get(path)
        assert response.status_code == 200, response.text
        headers = response.headers
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert headers["Permissions-Policy"]
        assert headers["Cross-Origin-Opener-Policy"] == "same-origin"
        assert "max-age=" in headers["Strict-Transport-Security"]
        csp = headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "object-src 'none'" in csp


def test_csrf_cookie_issued_on_login(env: tuple[TestClient, Path]) -> None:
    client, _ = env
    token = client.cookies.get("poly_csrf")
    assert token and len(token) >= 20


def test_cross_site_origin_write_is_rejected_and_audited(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    response = client.post(
        "/api/v1/threads",
        json={"title": "csrf"},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "FORBIDDEN"
    assert error["details"]["reason"] == "origin_not_allowed"
    assert response.headers["X-Frame-Options"] == "DENY"

    conn = m.connect(db)
    try:
        rows = conn.execute(
            "SELECT action, result, detail_json FROM audit_log"
            " WHERE action = 'security.origin_rejected'"
        ).fetchall()
        assert rows
        assert str(rows[-1]["result"]) == "denied"
        assert "evil.example" in str(rows[-1]["detail_json"])
    finally:
        conn.close()


def test_same_origin_cookie_write_requires_double_submit_token(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    origin = {"Origin": "http://testserver"}
    missing = client.post(
        "/api/v1/threads", json={"title": "no-token"}, headers=origin,
    )
    assert missing.status_code == 403, missing.text
    assert missing.json()["error"]["details"]["reason"] == "csrf_token_invalid"

    csrf = client.cookies.get("poly_csrf")
    assert csrf
    created = client.post(
        "/api/v1/threads",
        json={"title": "with-token"},
        headers={**origin, "X-CSRF-Token": csrf},
    )
    assert created.status_code == 201, created.text

    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT action FROM audit_log WHERE action = 'security.csrf_rejected'"
        ).fetchone()
        assert row is not None
    finally:
        conn.close()


def test_cross_site_login_and_public_callbacks(
    env: tuple[TestClient, Path],
) -> None:
    client, _ = env
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert bad_login.status_code == 403
    assert bad_login.json()["error"]["details"]["reason"] == "origin_not_allowed"

    # Public callbacks are whitelisted from CSRF/origin checks.
    callback = client.post(
        "/api/v1/webhooks/nonexistent", json={},
        headers={"Origin": "https://external.example"},
    )
    assert callback.status_code == 404, callback.text


def test_rate_limit_returns_429_retry_after_and_audit(tmp_path: Path) -> None:
    client, db = _make_client(tmp_path, rate_limit=2)
    with client:
        _login(client)
        # Login is keyed by IP (no session yet); authenticated requests use the
        # verified user identity, so the 2/min bucket allows two calls here.
        first = client.get("/api/v1/threads")
        assert first.status_code == 200, first.text
        second = client.get("/api/v1/threads")
        assert second.status_code == 200, second.text
        limited = client.get("/api/v1/threads")
        assert limited.status_code == 429, limited.text
        assert int(limited.headers["Retry-After"]) >= 1
        assert limited.headers["X-Frame-Options"] == "DENY"
        error = limited.json()["error"]
        assert error["code"] == "RATE_LIMITED"
        assert error["details"]["reason"] == "api_rate_limited"
        assert error["details"]["route"] == "/api/v1/threads"

        conn = m.connect(db)
        try:
            row = conn.execute(
                "SELECT detail_json FROM audit_log"
                " WHERE action = 'security.rate_limited'"
            ).fetchone()
            assert row is not None
            assert "api_rate_limited" in str(row["detail_json"])
        finally:
            conn.close()


def test_rate_limit_whitelist_paths() -> None:
    assert is_rate_limit_exempt("GET", "/healthz")
    assert is_rate_limit_exempt("GET", "/assets/index.js")
    assert is_rate_limit_exempt("GET", "/api/v1/threads/th_1/events")
    assert is_rate_limit_exempt("POST", "/api/v1/webhooks/src_1")
    assert is_rate_limit_exempt("POST", "/api/v1/channels/feishu/ch_1/events")
    assert is_rate_limit_exempt("OPTIONS", "/api/v1/threads")
    assert not is_rate_limit_exempt("GET", "/api/v1/threads")
