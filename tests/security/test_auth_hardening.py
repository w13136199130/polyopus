"""V1-03: refresh rotation, API keys, MFA and step-up."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.identity import admin, mfa
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin, hash_password
from polyopus.platform.security import tokens

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "pw"


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "auth.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    now = int(time.time())
    conn.execute(
        "INSERT INTO users (tenant_id, user_id, username, display_name,"
        " password_hash, status, is_owner, created_at, updated_at)"
        " VALUES ('default', 'u_1', 'alice', 'alice', ?, 'active', 1, ?, ?)",
        (hash_password(PASSWORD), now, now),
    )
    conn.close()
    settings = Settings(db_path=db, secret_key="s", access_ttl_seconds=3600,
                        session_ttl_seconds=86400, embedded_worker=False,
                        refresh_grace_seconds=0)
    with TestClient(create_app(settings)) as c:
        yield c


def login(client: TestClient, **extra: object) -> dict:
    response = client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD, **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()


def token_login(client: TestClient, **extra: object) -> dict:
    response = client.post("/api/v1/auth/token", json={
        "username": "alice", "password": PASSWORD, **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_refresh_rotation_and_reuse_revokes_family(client: TestClient) -> None:
    first = token_login(client)
    refreshed = client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": first["refreshToken"]},
    )
    assert refreshed.status_code == 200, refreshed.text
    second = refreshed.json()
    assert second["refreshToken"] != first["refreshToken"]

    # Replaying the rotated token burns the whole family.
    replay = client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": first["refreshToken"]},
    )
    assert replay.status_code == 401
    after = client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": second["refreshToken"]},
    )
    assert after.status_code == 401


def test_browser_login_and_refresh_keep_tokens_in_cookies(
    client: TestClient,
) -> None:
    response = client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert "accessToken" not in body and "refreshToken" not in body
    cookies = "\n".join(response.headers.get_list("set-cookie"))
    assert "poly_refresh=" in cookies and "HttpOnly" in cookies
    assert "Max-Age=86400" in cookies
    assert client.get("/api/v1/auth/me").status_code == 200

    refreshed = client.post("/api/v1/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json() == {"expiresIn": 3600}
    assert client.get("/api/v1/auth/me").status_code == 200


def test_token_endpoint_is_independent_from_browser_cookies(
    client: TestClient,
) -> None:
    first = token_login(client)
    assert first["accessToken"] and first["refreshToken"]
    headers = {"Authorization": f"Bearer {first['accessToken']}"}
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    refreshed = client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": first["refreshToken"]},
    )
    assert refreshed.status_code == 200, refreshed.text
    body = refreshed.json()
    assert set(body) == {"accessToken", "refreshToken", "expiresIn"}
    assert body["refreshToken"] != first["refreshToken"]


def test_refresh_grace_allows_concurrent_tabs(client: TestClient) -> None:
    client.app.state.settings.refresh_grace_seconds = 10
    first = token_login(client)
    first_refresh = first["refreshToken"]
    one = client.post(
        "/api/v1/auth/token/refresh", json={"refreshToken": first_refresh},
    )
    assert one.status_code == 200, one.text
    # The second tab presents the same old cookie inside the grace window.
    two = client.post(
        "/api/v1/auth/token/refresh", json={"refreshToken": first_refresh},
    )
    assert two.status_code == 200, two.text
    # Both sibling sessions stay usable; the old token did not burn the family.
    assert client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": one.json()["refreshToken"]},
    ).status_code == 200
    assert client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": two.json()["refreshToken"]},
    ).status_code == 200


def test_disabled_user_loses_access_and_refresh(client: TestClient) -> None:
    first = token_login(client)
    conn = m.connect(client.app.state.settings.db_path)
    try:
        conn.execute(
            "UPDATE users SET status = 'disabled' WHERE user_id = 'u_1'"
        )
        conn.commit()
    finally:
        conn.close()
    assert client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {first['accessToken']}"},
    ).status_code == 401
    assert client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": first["refreshToken"]},
    ).status_code == 401


def test_logout_revokes_the_whole_refresh_family(client: TestClient) -> None:
    first = token_login(client)
    rotated = client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": first["refreshToken"]},
    )
    assert rotated.status_code == 200, rotated.text
    second = rotated.json()
    assert client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {second['accessToken']}"},
    ).status_code == 200
    assert client.post(
        "/api/v1/auth/token/refresh",
        json={"refreshToken": second["refreshToken"]},
    ).status_code == 401


def test_api_keys_are_scoped_and_need_step_up(client: TestClient) -> None:
    login(client)
    denied = client.post("/api/v1/me/api-keys", json={
        "name": "no-step-up", "scopes": ["ticket:read"],
    })
    assert denied.status_code == 401
    assert denied.json()["error"]["code"] == "REAUTH_REQUIRED"

    reauth = client.post("/api/v1/auth/reauth", json={"password": PASSWORD})
    assert reauth.status_code == 200, reauth.text
    created = client.post("/api/v1/me/api-keys", json={
        "name": "reader", "scopes": ["ticket:read"],
    })
    assert created.status_code == 201, created.text
    key = created.json()["secret"]

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/v1/tickets", headers=headers).status_code == 200
    assert client.get("/api/v1/admin/audit", headers=headers).status_code == 403

    # Revocation is a step-up action; re-auth as the session user first.
    login(client)
    client.post("/api/v1/auth/reauth", json={"password": PASSWORD})
    revoked = client.delete(f"/api/v1/me/api-keys/{created.json()['key']['id']}")
    assert revoked.status_code == 200
    client.cookies.clear()
    assert client.get("/api/v1/tickets", headers=headers).status_code == 401


def test_mfa_enroll_login_reauth_and_disable(client: TestClient) -> None:
    login(client)
    enrolled = client.post("/api/v1/auth/mfa/totp/enroll")
    assert enrolled.status_code == 200, enrolled.text
    secret = enrolled.json()["secret"]
    code = mfa.totp_at(secret, int(time.time()))
    verified = client.post("/api/v1/auth/mfa/totp/verify", json={"code": code})
    assert verified.status_code == 200, verified.text
    recovery = verified.json()["recoveryCodes"]
    assert len(recovery) == 8

    missing = client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD,
    })
    assert missing.status_code == 401
    assert missing.json()["error"]["details"]["mfaRequired"] is True

    current = mfa.totp_at(secret, int(time.time()))
    assert client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD, "mfaCode": current,
    }).status_code == 200

    # Recovery codes are one-time.
    assert client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD, "mfaCode": recovery[0],
    }).status_code == 200
    assert client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD, "mfaCode": recovery[0],
    }).status_code == 401

    # Replaying the same 30s TOTP step is rejected.
    assert client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD, "mfaCode": current,
    }).status_code == 401

    # Disable requires step-up; reauth itself needs a fresh MFA factor.
    assert client.post("/api/v1/auth/login", json={
        "username": "alice", "password": PASSWORD, "mfaCode": recovery[1],
    }).status_code == 200
    assert client.delete("/api/v1/auth/mfa/totp").status_code == 401
    reauth = client.post("/api/v1/auth/reauth", json={
        "password": PASSWORD, "mfaCode": recovery[2],
    })
    assert reauth.status_code == 200, reauth.text
    assert client.delete("/api/v1/auth/mfa/totp").status_code == 200


def test_token_in_query_is_rejected(client: TestClient) -> None:
    response = client.get("/api/v1/auth/me", params={"access_token": "x"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TOKEN_IN_QUERY"


def test_production_refuses_default_secret_key(tmp_path: Path) -> None:
    from polyopus.config import DEFAULT_INSECURE_SECRET

    insecure = Settings(
        env="prod",
        db_path=tmp_path / "prod.db",
        secret_key=DEFAULT_INSECURE_SECRET,
        allow_fake_model=False,
        embedded_worker=False,
    )
    with pytest.raises(RuntimeError, match="POLY_SECRET_KEY"):
        create_app(insecure)
    secure = Settings(
        env="prod",
        db_path=tmp_path / "prod.db",
        secret_key="a-long-random-production-secret",
        allow_fake_model=False,
        embedded_worker=False,
    )
    app = create_app(secure)
    assert app.state.settings.env == "prod"


def test_login_lockout_is_persistent_and_admin_can_unlock(tmp_path: Path) -> None:
    db = tmp_path / "lockout.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="admin-pw")
    bob = admin.create_user(
        conn, tenant_id="default", username="bob",
        display_name="Bob", password="bob-pw-123",
        roles=["member"], by="admin",
    )
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        login_max_attempts=3, login_lockout_seconds=60,
    )

    def bad_login() -> None:
        response = client.post("/api/v1/auth/login", json={
            "username": "bob", "password": "wrong-password",
        })
        assert response.status_code == 401

    with TestClient(create_app(settings)) as client:
        for _ in range(3):
            bad_login()
        locked = client.post("/api/v1/auth/login", json={
            "username": "bob", "password": "bob-pw-123",
        })
        assert locked.status_code == 423, locked.text
        assert locked.json()["error"]["code"] == "LOGIN_LOCKED"
        retry_after = locked.json()["error"]["details"]["retryAfter"]
        assert retry_after > 0
        assert locked.headers["Retry-After"] == str(retry_after)

    # A fresh app process/connection still sees the lockout from SQLite.
    with TestClient(create_app(settings)) as client:
        still_locked = client.post("/api/v1/auth/login", json={
            "username": "bob", "password": "bob-pw-123",
        })
        assert still_locked.status_code == 423, still_locked.text

        signed_in = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "admin-pw",
        })
        assert signed_in.status_code == 200, signed_in.text
        row = next(
            item for item in client.get("/api/v1/users").json()["items"]
            if item["username"] == "bob"
        )
        assert row["loginLockedUntil"] is not None
        assert row["loginFailedAttempts"] == 0

        unlocked = client.post(
            f"/api/v1/users/{bob['userId']}/unlock-login",
        )
        assert unlocked.status_code == 200, unlocked.text
        assert unlocked.json()["loginLockedUntil"] is None
        assert unlocked.json()["loginFailedAttempts"] == 0

        client.post("/api/v1/auth/logout")
        assert client.post("/api/v1/auth/login", json={
            "username": "bob", "password": "bob-pw-123",
        }).status_code == 200

def test_tampered_and_malformed_tokens_rejected() -> None:
    token = tokens.issue("unit-secret", {"sid": "se_1"}, 3600)
    body, signature = token.split(".", 1)
    assert tokens.verify("unit-secret", token)["sid"] == "se_1"
    tampered = f"{body}.{signature[:-2]}AA"
    with pytest.raises(tokens.TokenError, match="bad signature"):
        tokens.verify("unit-secret", tampered)
    with pytest.raises(tokens.TokenError, match="malformed"):
        tokens.verify("unit-secret", "not-a-token")
    with pytest.raises(tokens.TokenError, match="bad signature"):
        tokens.verify("different-secret", token)
