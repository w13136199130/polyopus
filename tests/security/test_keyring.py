"""LV1-03: purpose-isolated keyring, rotation, lazy migration, admin/CLI."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.models import service as model_service
from polyopus.domains.secrets import service as secrets_service
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.security import secretbox
from polyopus.platform.security.keyring_rotation import (
    rotate_database_secrets,
    verify_database_secrets,
)
from polyopus.platform.security.secretbox import KeyEntry, Keyring

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _legacy_v2(plaintext: str, key: str) -> str:
    nonce = os.urandom(12)
    key_bytes = hashlib.sha256(
        b"polyopus-secretbox-v2:" + key.encode()
    ).digest()
    cipher = AESGCM(key_bytes).encrypt(nonce, plaintext.encode(), None)
    return "v2:" + base64.urlsafe_b64encode(nonce + cipher).decode("ascii")


def _db(tmp_path: Path, name: str = "keyring.db"):
    conn = m.connect(tmp_path / name)
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def test_keyring_ciphertext_binds_kid_version_and_purpose() -> None:
    keyring = Keyring.single("master-secret", kid="k1", version=2)
    token = keyring.encrypt("provider-key", purpose="provider")
    assert token.startswith("v3:k1:2:")
    assert keyring.decrypt(token, purpose="provider") == "provider-key"
    with pytest.raises(ValueError):
        keyring.decrypt(token, purpose="connector")
    other = Keyring.single("master-secret", kid="k2", version=2)
    with pytest.raises(ValueError):
        other.decrypt(token, purpose="provider")


def test_previous_key_decrypts_and_migrates_to_active() -> None:
    old = Keyring.single("old-secret", kid="k_old", version=1)
    token = old.encrypt("connector-token", purpose="connector")
    new = Keyring(
        KeyEntry("k_new", "new-secret", 2),
        (KeyEntry("k_old", "old-secret", 1),),
    )
    plaintext, migrated = new.decrypt_migrate(token, purpose="connector")
    assert plaintext == "connector-token"
    assert migrated is not None and migrated.startswith("v3:k_new:2:")
    assert new.decrypt(migrated, purpose="connector") == "connector-token"
    with pytest.raises(ValueError):
        old.decrypt(migrated, purpose="connector")


def test_legacy_v2_ciphertext_decrypts_and_migrates() -> None:
    legacy = _legacy_v2("old-v2-secret", "old-secret")
    keyring = Keyring(
        KeyEntry("k_new", "new-secret", 1),
        (KeyEntry("k_old", "old-secret", 1),),
    )
    plaintext, migrated = keyring.decrypt_migrate(legacy, purpose="settings")
    assert plaintext == "old-v2-secret"
    assert migrated is not None and migrated.startswith("v3:k_new:1:")
    assert keyring.decrypt(migrated, purpose="settings") == "old-v2-secret"


def test_keyring_from_settings_and_lazy_provider_migration(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    secretbox.clear_configured_keyrings()
    try:
        old_kid = secretbox.default_kid("old-master")
        created = model_service.create_provider(
            conn, tenant_id="default", name="Old Provider",
            base_url="https://provider.example/v1", api_key="sk-old-value",
            models=["m1"], secret_key="old-master",
        )
        provider_id = str(created["providerId"])
        old_row = conn.execute(
            "SELECT api_key_enc FROM providers WHERE provider_id = ?",
            (provider_id,),
        ).fetchone()
        assert str(old_row[0]).startswith(f"v3:{old_kid}:1:")

        settings = Settings(
            secret_key="new-master", secret_key_id="k_new",
            secret_key_version=2,
            secret_keyring=json.dumps({
                old_kid: {"secret": "old-master", "version": 1},
            }),
        )
        keyring = Keyring.from_settings(settings)
        assert keyring.active.kid == "k_new"
        assert keyring.by_kid(old_kid) is not None
        secretbox.configure_from_settings(settings)
        # Old ciphertext remains readable and is re-encrypted on read.
        revealed = model_service.reveal_api_key(
            conn, tenant_id="default", provider_id=provider_id,
            secret_key="new-master",
        )
        assert revealed["apiKey"] == "sk-old-value"
        new_row = conn.execute(
            "SELECT api_key_enc FROM providers WHERE provider_id = ?",
            (provider_id,),
        ).fetchone()
        assert str(new_row[0]).startswith("v3:k_new:2:")
        assert str(new_row[0]) != str(old_row[0])
    finally:
        secretbox.clear_configured_keyrings()
        conn.close()


def test_batch_rotation_and_verify_re_encrypt_all_known_columns(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        old = Keyring.single("old-master", kid="k_old", version=1)
        new = Keyring(
            KeyEntry("k_new", "new-master", 2),
            (KeyEntry("k_old", "old-master", 1),),
        )
        now = int(time.time())
        conn.execute(
            "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
            " api_key_enc, status, enabled, created_at, updated_at)"
            " VALUES ('default', 'pv_r', 'P', 'openai_compat',"
            " 'https://x/v1', ?, 'authorized', 1, ?, ?)",
            (old.encrypt("provider-secret", purpose="provider"), now, now),
        )
        conn.execute(
            "INSERT INTO app_env_vars (tenant_id, name, value_enc, is_secret,"
            " created_at, updated_at) VALUES ('default', 'ENV_A', ?, 1, ?, ?)",
            (old.encrypt("env-secret", purpose="settings"), now, now),
        )
        conn.execute(
            "INSERT INTO secrets (secret_id, tenant_id, name, ciphertext,"
            " version, created_at) VALUES ('s1', 'default', 's1', ?, 1, ?)",
            (old.encrypt("managed-secret", purpose="secret"), now),
        )
        conn.commit()

        dry = rotate_database_secrets(conn, new, dry_run=True)
        assert dry["rotated"] == 3 and dry["errors"] == []
        assert conn.execute(
            "SELECT api_key_enc FROM providers WHERE provider_id = 'pv_r'"
        ).fetchone()[0].startswith("v3:k_old:")

        report = rotate_database_secrets(conn, new)
        assert report["rotated"] == 3
        assert report["errors"] == []
        assert report["activeKeyId"] == "k_new"
        assert conn.execute(
            "SELECT api_key_enc FROM providers WHERE provider_id = 'pv_r'"
        ).fetchone()[0].startswith("v3:k_new:2:")
        assert conn.execute(
            "SELECT value_enc FROM app_env_vars WHERE name = 'ENV_A'"
        ).fetchone()[0].startswith("v3:k_new:2:")
        assert conn.execute(
            "SELECT ciphertext FROM secrets WHERE secret_id = 's1'"
        ).fetchone()[0].startswith("v3:k_new:2:")

        verified = verify_database_secrets(conn, new)
        assert verified["errors"] == []
        assert verified["valid"] == 3
        assert verify_database_secrets(conn, old)["errors"]
    finally:
        conn.close()


def test_managed_secret_rotate_rollback_and_lazy_read(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        old = Keyring.single("old-master", kid="k_old", version=1)
        new = Keyring(
            KeyEntry("k_new", "new-master", 2),
            (KeyEntry("k_old", "old-master", 1),),
        )
        created = secrets_service.rotate_secret(
            conn, tenant_id="default", secret_id="app.secret",
            new_value="value-1", secret_key=old,
        )
        assert created["version"] == 1
        assert created["previousVersionKept"] is False
        rotated = secrets_service.rotate_secret(
            conn, tenant_id="default", secret_id="app.secret",
            new_value="value-2", secret_key=new,
        )
        assert rotated["version"] == 2
        assert rotated["previousVersionKept"] is True
        row = conn.execute(
            "SELECT ciphertext, previous_ciphertext FROM secrets"
            " WHERE secret_id = 'app.secret'"
        ).fetchone()
        assert str(row[0]).startswith("v3:k_new:2:")
        assert str(row[1]).startswith("v3:k_old:1:")
        assert secrets_service.get_secret(
            conn, tenant_id="default", secret_id="app.secret", secret_key=new,
        ) == "value-2"
        rolled = secrets_service.rollback_secret(
            conn, tenant_id="default", secret_id="app.secret", secret_key=new,
        )
        assert rolled["version"] == 1
        assert secrets_service.get_secret(
            conn, tenant_id="default", secret_id="app.secret", secret_key=new,
        ) == "value-1"
    finally:
        conn.close()


def test_admin_secret_rotate_endpoint_audits_without_ciphertext(
    tmp_path: Path,
) -> None:
    db = tmp_path / "secrets-api.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pw")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="api-master-secret", secret_key_id="k_api",
        secret_key_version=3, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "pw",
        })
        assert login.status_code == 200, login.text
        first = client.post(
            "/api/v1/admin/secrets/my-secret/rotate",
            json={"newValueCipher": "super-secret-v1"},
        )
        assert first.status_code == 200, first.text
        assert first.json()["version"] == 1
        assert first.json()["previousVersionKept"] is False
        second = client.post(
            "/api/v1/admin/secrets/my-secret/rotate",
            json={"newValueCipher": "super-secret-v2"},
        )
        assert second.status_code == 200, second.text
        assert second.json()["version"] == 2
        assert second.json()["previousVersionKept"] is True

        batch = client.post(
            "/api/v1/admin/secrets/all/rotate",
            json={"newValueCipher": "unused"},
        )
        assert batch.status_code == 200, batch.text
        assert batch.json()["id"] == "all"

    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT ciphertext, previous_ciphertext FROM secrets"
            " WHERE secret_id = 'my-secret'"
        ).fetchone()
        assert row is not None
        assert str(row[0]).startswith("v3:k_api:3:")
        assert "super-secret" not in str(row[0])
        plain, _new = secretbox.decrypt_migrate(
            str(row[0]), "api-master-secret", purpose="secret",
        )
        assert plain == "super-secret-v2"
        rows = conn.execute(
            "SELECT detail_json FROM audit_log WHERE action = 'secret.rotated'"
        ).fetchall()
        assert rows
        for item in rows:
            text = str(item["detail_json"])
            assert "super-secret" not in text
            assert "v3:" not in text
    finally:
        conn.close()


def test_cli_secrets_rotate_and_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from polyopus.cli import main as cli_main

    db = tmp_path / "cli-keyring.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    old = Keyring.single("cli-old", kid="k_old", version=1)
    now = int(time.time())
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " api_key_enc, status, enabled, created_at, updated_at)"
        " VALUES ('default', 'pv_cli', 'CLI', 'openai_compat',"
        " 'https://x/v1', ?, 'authorized', 1, ?, ?)",
        (old.encrypt("cli-provider-secret", purpose="provider"), now, now),
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("POLY_DB_PATH", str(db))
    monkeypatch.setenv("POLY_CONFIG_FILE", str(tmp_path / "missing-config.json"))
    monkeypatch.setenv("POLY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("POLY_SECRET_KEY", "cli-new")
    monkeypatch.setenv("POLY_SECRET_KEY_ID", "k_new")
    monkeypatch.setenv("POLY_SECRET_KEY_VERSION", "2")
    monkeypatch.setenv("POLY_SECRET_KEYRING", json.dumps({
        "k_old": {"secret": "cli-old", "version": 1},
    }))
    secretbox.clear_configured_keyrings()
    try:
        assert cli_main.main(["secrets", "rotate", "--dry-run"]) == 0
        conn = m.connect(db)
        try:
            before = conn.execute(
                "SELECT api_key_enc FROM providers WHERE provider_id = 'pv_cli'"
            ).fetchone()[0]
            assert str(before).startswith("v3:k_old:1:")
        finally:
            conn.close()
        assert cli_main.main(["secrets", "rotate"]) == 0
        assert cli_main.main(["secrets", "verify"]) == 0
        conn = m.connect(db)
        try:
            after = conn.execute(
                "SELECT api_key_enc FROM providers WHERE provider_id = 'pv_cli'"
            ).fetchone()[0]
            assert str(after).startswith("v3:k_new:2:")
            audit_row = conn.execute(
                "SELECT action, detail_json FROM audit_log"
                " WHERE action = 'secret.rotated'"
            ).fetchone()
            assert audit_row is not None
            assert "v3:" not in str(audit_row["detail_json"])
            assert "cli-provider-secret" not in str(audit_row["detail_json"])
        finally:
            conn.close()
    finally:
        secretbox.clear_configured_keyrings()
