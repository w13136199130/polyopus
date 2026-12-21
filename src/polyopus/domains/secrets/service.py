"""Managed secrets with dual-version rotation history (LV1-03).

Rows are encrypted with the purpose-isolated ``secret`` key from the process
keyring. Rotation keeps the previous ciphertext/version so an operator can
roll back one step; reads lazily migrate old envelopes to the active key.
"""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any, cast

from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

_SECRET_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _now() -> int:
    return int(time.time())


def _secret_id(value: str) -> str:
    clean = (value or "").strip()
    if not _SECRET_ID_RE.match(clean):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "secretId", "reason": "invalid"},
        )
    return clean


def _row(
    conn: sqlite3.Connection, tenant_id: str, secret_id: str,
) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        "SELECT * FROM secrets WHERE tenant_id = ? AND secret_id = ?",
        (tenant_id, secret_id),
    ).fetchone())


def _plaintext_input(
    value: str, keyring: secretbox.Keyring,
) -> str:
    text = str(value)
    if secretbox.is_sealed(text):
        try:
            return keyring.decrypt(text, purpose="secret")
        except ValueError as exc:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "newValueCipher", "reason": "invalid_cipher"},
            ) from exc
    return text


def rotate_secret(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    secret_id: str,
    new_value: str,
    secret_key: secretbox.SecretKey,
    name: str = "",
) -> dict[str, Any]:
    """Create or rotate one managed secret; keeps the previous version."""
    clean_id = _secret_id(secret_id)
    keyring = secretbox.resolve_keyring(secret_key)
    plaintext = _plaintext_input(new_value, keyring)
    sealed = keyring.encrypt(plaintext, purpose="secret")
    now = _now()
    row = _row(conn, tenant_id, clean_id)
    if row is None:
        clean_name = (name or clean_id).strip()[:200] or clean_id
        conn.execute(
            "INSERT INTO secrets"
            " (secret_id, tenant_id, name, ciphertext, version, created_at,"
            "  rotated_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
            (clean_id, tenant_id, clean_name, sealed, now, now),
        )
        conn.commit()
        return {
            "id": clean_id,
            "name": clean_name,
            "version": 1,
            "rotatedAt": now,
            "previousVersionKept": False,
        }
    version = int(row["version"]) + 1
    conn.execute(
        "UPDATE secrets SET previous_ciphertext = ciphertext,"
        " previous_version = version, ciphertext = ?, version = ?,"
        " rotated_at = ? WHERE tenant_id = ? AND secret_id = ?",
        (sealed, version, now, tenant_id, clean_id),
    )
    conn.commit()
    return {
        "id": clean_id,
        "name": str(row["name"]),
        "version": version,
        "rotatedAt": now,
        "previousVersionKept": bool(row["ciphertext"]),
    }


def rollback_secret(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    secret_id: str,
    secret_key: secretbox.SecretKey,
) -> dict[str, Any]:
    """Restore the previous version (one-step rollback) for a secret row."""
    clean_id = _secret_id(secret_id)
    keyring = secretbox.resolve_keyring(secret_key)
    row = _row(conn, tenant_id, clean_id)
    if row is None:
        raise AppError("NOT_FOUND", details={"secretId": clean_id})
    previous = str(row["previous_ciphertext"] or "")
    previous_version = row["previous_version"]
    if not previous or previous_version is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "no_previous_version", "secretId": clean_id},
        )
    # Ensure the previous envelope is still readable with the current keyring
    # before switching the live row back.
    keyring.decrypt(previous, purpose="secret")
    now = _now()
    conn.execute(
        "UPDATE secrets SET ciphertext = ?, version = ?, previous_ciphertext = ?,"
        " previous_version = ?, rotated_at = ?"
        " WHERE tenant_id = ? AND secret_id = ?",
        (
            previous, int(previous_version), str(row["ciphertext"]),
            int(row["version"]), now, tenant_id, clean_id,
        ),
    )
    conn.commit()
    return {
        "id": clean_id,
        "name": str(row["name"]),
        "version": int(previous_version),
        "rotatedAt": now,
        "previousVersionKept": True,
    }


def get_secret(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    secret_id: str,
    secret_key: secretbox.SecretKey,
) -> str:
    """Decrypt a managed secret, lazily migrating its envelope if needed."""
    clean_id = _secret_id(secret_id)
    row = _row(conn, tenant_id, clean_id)
    if row is None:
        raise AppError("NOT_FOUND", details={"secretId": clean_id})
    keyring = secretbox.resolve_keyring(secret_key)
    raw = str(row["ciphertext"] or "")
    try:
        plaintext, migrated = keyring.decrypt_migrate(raw, purpose="secret")
    except ValueError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "decrypt_failed", "secretId": clean_id},
        ) from exc
    if migrated is not None:
        conn.execute(
            "UPDATE secrets SET ciphertext = ?"
            " WHERE tenant_id = ? AND secret_id = ?",
            (migrated, tenant_id, clean_id),
        )
        conn.commit()
    return plaintext


__all__ = ["get_secret", "rollback_secret", "rotate_secret"]
