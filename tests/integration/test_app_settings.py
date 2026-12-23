"""Admin application settings: env vars, observability, captcha, passkeys,
HTTPS precheck and update metadata."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.app_settings import service as app_settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "app-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db = tmp_path / "app.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="app-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        config_file=tmp_path / "config.json",
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, db


def test_snapshot_and_env_var_crud(env: tuple[TestClient, Path]) -> None:
    client, db = env
    snapshot = client.get("/api/v1/admin/app")
    assert snapshot.status_code == 200, snapshot.text
    body = snapshot.json()
    assert body["envVars"] == []
    assert body["observability"]["enabled"] is False
    assert body["observability"]["effective"] is False
    assert body["observability"]["traceExport"] is False
    assert body["observability"]["reason"] == "langfuse_trace_export_not_integrated"
    assert body["captcha"]["provider"] == "default"
    assert body["captcha"]["effective"] is False
    assert body["captcha"]["reason"] == "captcha_not_integrated"
    assert body["passkeys"]["loginEnabled"] is False
    assert body["passkeys"]["effective"] is False
    assert body["passkeys"]["reason"] == "webauthn_not_integrated"
    assert body["update"]["mode"] == "not_integrated"
    assert body["update"]["latestVersion"] == ""
    assert body["update"]["checked"] is False
    assert body["config"]["readOnly"] is False
    assert body["config"]["raw"]["bind_host"] == "127.0.0.1"
    assert body["config"]["deployment"]["env"] == "test"
    assert "secret_key" not in str(body["config"]["raw"])
    assert "api_key" not in str(body["config"]["raw"])

    created = client.post("/api/v1/admin/app/env-vars", json={
        "name": "SEARCH_API_KEY", "value": "sk-search-secret", "secret": True,
    })
    assert created.status_code == 201, created.text
    assert created.json()["secret"] is True
    assert "sk-search-secret" not in str(created.json())

    plain = client.post("/api/v1/admin/app/env-vars", json={
        "name": "PLAIN_VALUE", "value": "hello", "secret": False,
    })
    assert plain.status_code == 201, plain.text
    assert plain.json()["value"] == "hello"

    listed = client.get("/api/v1/admin/app").json()["envVars"]
    assert {row["name"] for row in listed} == {"SEARCH_API_KEY", "PLAIN_VALUE"}
    secret_row = next(row for row in listed if row["name"] == "SEARCH_API_KEY")
    assert secret_row["value"] == ""

    conn = m.connect(db)
    try:
        stored = conn.execute(
            "SELECT value_enc FROM app_env_vars WHERE name = 'SEARCH_API_KEY'"
        ).fetchone()
        assert stored is not None and "sk-search-secret" not in str(stored[0])
        assert app_settings.runtime_env(conn, "default", "app-secret") == {
            "SEARCH_API_KEY": "sk-search-secret",
            "PLAIN_VALUE": "hello",
        }
    finally:
        conn.close()

    revealed = client.post("/api/v1/admin/app/env-vars/SEARCH_API_KEY/reveal")
    assert revealed.status_code == 200, revealed.text
    assert revealed.json()["value"] == "sk-search-secret"

    updated = client.patch("/api/v1/admin/app/env-vars/SEARCH_API_KEY", json={
        "value": "sk-new",
    })
    assert updated.status_code == 200, updated.text
    assert client.post(
        "/api/v1/admin/app/env-vars/SEARCH_API_KEY/reveal"
    ).json()["value"] == "sk-new"

    bad_name = client.post("/api/v1/admin/app/env-vars", json={
        "name": "1BAD-NAME", "value": "x",
    })
    assert bad_name.status_code == 400

    removed = client.delete("/api/v1/admin/app/env-vars/PLAIN_VALUE")
    assert removed.status_code == 200, removed.text
    assert len(client.get("/api/v1/admin/app").json()["envVars"]) == 1


def test_observability_captcha_passkeys_https_and_update(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    snapshot = client.get("/api/v1/admin/app").json()
    assert snapshot["observability"]["supported"] is False
    assert snapshot["observability"]["reason"] == "langfuse_trace_export_not_integrated"
    assert snapshot["captcha"]["supported"] is False
    assert snapshot["captcha"]["reason"] == "captcha_not_integrated"
    assert snapshot["passkeys"]["supported"] is False
    assert snapshot["passkeys"]["reason"] == "webauthn_not_integrated"
    assert snapshot["https"]["supported"] is False
    assert snapshot["https"]["localCheckSupported"] is True
    assert snapshot["https"]["reason"] == "acme_not_integrated"
    assert snapshot["update"]["supported"] is False
    assert snapshot["update"]["reason"] == "update_not_integrated"

    # O-25: no-op writes are rejected explicitly instead of returning 200.
    unsupported = (
        ("/api/v1/admin/app/observability", {
            "enabled": True, "baseUrl": "https://cloud.langfuse.com",
            "publicKey": "pk-lf", "secretKey": "sk-lf",
        }, "observability", "langfuse_trace_export_not_integrated"),
        ("/api/v1/admin/app/captcha", {"provider": "turnstile"},
         "captcha", "captcha_not_integrated"),
        ("/api/v1/admin/app/passkeys", {
            "loginEnabled": True, "rpId": "example.com",
            "rpName": "PolyOpus", "origins": ["https://example.com"],
        }, "passkeys", "webauthn_not_integrated"),
    )
    for url, payload, field, reason in unsupported:
        response = client.put(url, json=payload)
        assert response.status_code == 400, response.text
        details = response.json()["error"]["details"]
        assert details["field"] == field
        assert details["supported"] is False
        assert details["reason"] == reason
        assert details["note"]
    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT config_json FROM app_settings WHERE tenant_id = 'default'"
        ).fetchone()
        assert row is None
    finally:
        conn.close()

    https = client.post("/api/v1/admin/app/https/check", json={
        "domain": "example.com", "staging": False,
    })
    assert https.status_code == 200, https.text
    assert len(https.json()["steps"]) == 6
    assert "Let's Encrypt" in https.json()["message"]
    assert https.json()["mode"] == "local_configuration_check"
    assert https.json()["supported"] is False
    assert https.json()["localCheckSupported"] is True
    assert https.json()["reason"] == "acme_not_integrated"
    assert https.json()["acmeIntegrated"] is False
    assert https.json()["certificateIssued"] is False
    assert https.json()["stagingRequested"] is False

    update = client.get("/api/v1/admin/app/update")
    assert update.status_code == 200, update.text
    assert update.json()["currentVersion"]
    assert update.json()["latestVersion"] == ""
    assert update.json()["updateAvailable"] is False
    assert update.json()["supported"] is False
    assert update.json()["mode"] == "not_integrated"
    assert update.json()["reason"] == "update_not_integrated"
    assert update.json()["checked"] is False
    assert "未接入" in update.json()["note"]


def test_security_posture_reflects_real_state(
    env: tuple[TestClient, Path],
) -> None:
    client, _db = env
    before = client.get("/api/v1/admin/security")
    assert before.status_code == 200, before.text
    posture = before.json()["posture"]
    assert isinstance(posture["workspaceJail"], bool)
    assert posture["pluginSignature"] == "no_plugins"
    assert posture["mfa"] == "totp_available"
    assert posture["mfaTotalUsers"] >= 1
    assert posture["mfaEnrolledUsers"] == 0

    installed = client.post("/api/v1/plugins/market/unit-convert/install")
    assert installed.status_code == 200, installed.text
    after = client.get("/api/v1/admin/security").json()["posture"]
    assert after["pluginSignature"] == "verified"
    client.delete("/api/v1/plugins/unit-convert")


def test_app_config_save_validate_and_overlay(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    snapshot = client.get("/api/v1/admin/app").json()["config"]["raw"]
    updated = dict(snapshot)
    updated.update({
        "bind_host": "0.0.0.0",
        "port": 8123,
        "log_level": "debug",
        "max_upload_mb": 25,
        "cors_origins": ["https://example.com"],
    })
    updated["tls"] = {**snapshot["tls"], "enabled": True, "domains": ["example.com"]}
    saved = client.put("/api/v1/admin/app/config", json={"config": updated})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["saved"] is True and body["restartRequired"] is True
    raw = body["config"]["raw"]
    assert raw["bind_host"] == "0.0.0.0"
    assert raw["port"] == 8123
    assert raw["log_level"] == "debug"
    assert raw["max_upload_mb"] == 25
    assert raw["cors_origins"] == ["https://example.com"]
    assert raw["tls"]["enabled"] is True
    config_path = Path(body["config"]["path"])
    assert config_path.is_file()
    assert "8123" in config_path.read_text(encoding="utf-8")

    bad = dict(updated, log_level="loud")
    rejected = client.put("/api/v1/admin/app/config", json={"config": bad})
    assert rejected.status_code == 400
    assert rejected.json()["error"]["code"] == "VALIDATION_FAILED"

    bad_port = dict(updated, port=99999)
    assert client.put(
        "/api/v1/admin/app/config", json={"config": bad_port}
    ).status_code == 400


def test_auto_backup_maybe_run_respects_interval(
    env: tuple[TestClient, Path],
) -> None:
    from polyopus.domains.backup import service as backup
    from polyopus.workers import backup_loop

    client, db = env
    updated = client.put("/api/v1/admin/backup/auto", json={
        "autoEnabled": True, "intervalHours": 24, "retentionCount": 3,
        "includes": {"db": True, "workspace": False, "artifacts": False},
    })
    assert updated.status_code == 200, updated.text
    settings = client.app.state.settings
    conn = m.connect(db)
    try:
        now = int(time.time())
        first = backup_loop.maybe_run(
            conn, db_path=settings.resolved_db_path(),
            data_dir=Path(settings.data_dir),
            workspace_dir=Path(settings.workspace_dir),
            now=now,
        )
        assert first is not None
        second = backup_loop.maybe_run(
            conn, db_path=settings.resolved_db_path(),
            data_dir=Path(settings.data_dir),
            workspace_dir=Path(settings.workspace_dir),
            now=now + 3600,
        )
        assert second is None
        assert backup.get_status(conn)["busy"] is False
    finally:
        conn.close()
