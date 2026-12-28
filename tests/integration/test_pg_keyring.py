"""PostgreSQL keyring rotation without implicit rowid."""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.security.keyring_rotation import (
    rotate_database_secrets,
    verify_database_secrets,
)
from polyopus.platform.security.secretbox import KeyEntry, Keyring

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PG_DSN = os.environ.get("POLY_TEST_PG_DSN", "").strip()

pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="POLY_TEST_PG_DSN not configured",
)


@pytest.fixture(scope="module")
def pg_conn() -> Iterator[object]:
    conn = open_connection(PG_DSN)
    try:
        m.apply(conn, m.discover(MIGRATIONS, dialect="postgresql"))
        yield conn
    finally:
        conn.close()


def test_pg_keyring_rotation_uses_explicit_primary_keys(pg_conn: object) -> None:
    conn = pg_conn
    old = Keyring.single("old-master", kid="k_old", version=1)
    new = Keyring(
        KeyEntry("k_new", "new-master", 2),
        (KeyEntry("k_old", "old-master", 1),),
    )
    now = int(time.time())
    suffix = secrets.token_hex(4)
    provider_id = f"pv_{suffix}"
    secret_id = f"sec_{suffix}"
    tenant = f"pgkey_{suffix}"
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " api_key_enc, status, enabled, created_at, updated_at)"
        " VALUES (?, ?, ?, 'openai_compat', 'https://x/v1', ?, 'authorized', 1, ?, ?)",
        (
            tenant, provider_id, f"P {suffix}",
            old.encrypt("provider-secret", purpose="provider"), now, now,
        ),
    )
    conn.execute(
        "INSERT INTO app_env_vars (tenant_id, name, value_enc, is_secret,"
        " created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
        (tenant, "ENV_PG", old.encrypt("env-secret", purpose="settings"), now, now),
    )
    conn.execute(
        "INSERT INTO secrets (secret_id, tenant_id, name, ciphertext,"
        " version, created_at) VALUES (?, ?, ?, ?, 1, ?)",
        (
            secret_id, tenant, f"S {suffix}",
            old.encrypt("managed-secret", purpose="secret"), now,
        ),
    )
    conn.commit()

    dry = rotate_database_secrets(conn, new, dry_run=True)
    assert dry["rotated"] == 3
    assert dry["errors"] == []

    report = rotate_database_secrets(conn, new)
    assert report["rotated"] == 3
    assert report["errors"] == []
    assert report["activeKeyId"] == "k_new"
    provider = conn.execute(
        "SELECT api_key_enc FROM providers WHERE provider_id = ?",
        (provider_id,),
    ).fetchone()
    assert str(provider["api_key_enc"]).startswith("v3:k_new:2:")
    env = conn.execute(
        "SELECT value_enc FROM app_env_vars WHERE tenant_id = ? AND name = ?",
        (tenant, "ENV_PG"),
    ).fetchone()
    assert str(env["value_enc"]).startswith("v3:k_new:2:")
    secret = conn.execute(
        "SELECT ciphertext FROM secrets WHERE secret_id = ?",
        (secret_id,),
    ).fetchone()
    assert str(secret["ciphertext"]).startswith("v3:k_new:2:")

    verified = verify_database_secrets(conn, new)
    assert verified["errors"] == []
    assert verified["valid"] >= 3
    assert verify_database_secrets(conn, old)["errors"]
