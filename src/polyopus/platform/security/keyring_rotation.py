"""Batch keyring migration/verification for encrypted DB columns (LV1-03).

Known encrypted columns are re-encrypted with the active key/purpose when
they still use a legacy envelope, a previous key id or a different purpose.
The same registry backs the admin/CLI rotation and verification helpers.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from polyopus.platform.db.tx import transaction
from polyopus.platform.security import secretbox

# (table, column, purpose)
COLUMN_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("providers", "api_key_enc", "provider"),
    ("model_services", "api_key_enc", "provider"),
    ("connector_instances", "config_enc", "connector"),
    ("connector_oauth_states", "verifier_enc", "connector"),
    ("channels", "credential_ref", "channel"),
    ("user_mfa", "secret_enc", "mfa"),
    ("user_mfa", "recovery_codes_enc", "mfa"),
    ("storage_backends", "secret_enc", "storage"),
    ("app_env_vars", "value_enc", "settings"),
    ("secrets", "ciphertext", "secret"),
    ("secrets", "previous_ciphertext", "secret"),
)

# Explicit row keys: PostgreSQL has no implicit rowid; app_env_vars uses a
# composite primary key.
_TABLE_KEYS: dict[str, tuple[str, ...]] = {
    "providers": ("id",),
    "model_services": ("id",),
    "connector_instances": ("id",),
    "connector_oauth_states": ("id",),
    "channels": ("id",),
    "user_mfa": ("id",),
    "storage_backends": ("id",),
    "app_env_vars": ("tenant_id", "name"),
    "secrets": ("id",),
}


def _rotate_app_settings(
    conn: sqlite3.Connection, keyring: secretbox.Keyring, *, dry_run: bool,
) -> tuple[int, int, int, list[dict[str, str]]]:
    scanned = rotated = skipped = 0
    errors: list[dict[str, str]] = []
    try:
        rows = conn.execute(
            "SELECT tenant_id, config_json FROM app_settings",
        ).fetchall()
    except sqlite3.OperationalError:
        return 0, 0, 0, []
    for row in rows:
        tenant = str(row[0])
        try:
            config = json.loads(str(row[1] or "{}"))
        except ValueError:
            continue
        if not isinstance(config, dict):
            continue
        obs = config.get("observability")
        if not isinstance(obs, dict):
            continue
        token = obs.get("secretKeyEnc")
        if not isinstance(token, str) or not token:
            continue
        scanned += 1
        try:
            _plain, new_token = keyring.decrypt_migrate(
                token, purpose="settings",
            )
        except Exception:  # noqa: BLE001 - unreadable ciphertext reported
            errors.append({
                "table": "app_settings", "column": "observability.secretKeyEnc",
                "error": "decrypt_failed",
            })
            continue
        if new_token is None:
            skipped += 1
            continue
        rotated += 1
        if dry_run:
            continue
        obs["secretKeyEnc"] = new_token
        conn.execute(
            "UPDATE app_settings SET config_json = ? WHERE tenant_id = ?",
            (json.dumps(config, ensure_ascii=False), tenant),
        )
    return scanned, rotated, skipped, errors


def rotate_database_secrets(
    conn: sqlite3.Connection,
    secret_key: secretbox.SecretKey,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Re-encrypt all known secret columns with the active keyring entry."""
    keyring = secretbox.resolve_keyring(secret_key)
    scanned = rotated = skipped = 0
    errors: list[dict[str, str]] = []

    def run() -> None:
        nonlocal scanned, rotated, skipped
        for table, column, purpose in COLUMN_TARGETS:
            keys = _TABLE_KEYS.get(table, ("id",))
            key_select = ", ".join(keys)
            key_where = " AND ".join(f"{key} = ?" for key in keys)
            try:
                rows = conn.execute(
                    f"SELECT {key_select}, {column} AS value FROM {table}"
                    f" WHERE {column} IS NOT NULL AND {column} != ''",
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for row in rows:
                token = str(row["value"])
                scanned += 1
                try:
                    plain, new_token = keyring.decrypt_migrate(
                        token, purpose=purpose,
                    )
                except Exception:  # noqa: BLE001 - report unreadable rows
                    errors.append({
                        "table": table, "column": column,
                        "error": "decrypt_failed",
                    })
                    continue
                if new_token is None:
                    skipped += 1
                    continue
                rotated += 1
                if dry_run:
                    continue
                params = [new_token, *(row[key] for key in keys)]
                conn.execute(
                    f"UPDATE {table} SET {column} = ? WHERE {key_where}",
                    params,
                )
                del plain
        a_scanned, a_rotated, a_skipped, a_errors = _rotate_app_settings(
            conn, keyring, dry_run=dry_run,
        )
        scanned += a_scanned
        rotated += a_rotated
        skipped += a_skipped
        errors.extend(a_errors)

    if dry_run:
        run()
    else:
        with transaction(conn):
            run()
    return {
        "activeKeyId": keyring.active.kid,
        "activeKeyVersion": keyring.active.version,
        "scanned": scanned,
        "rotated": rotated,
        "skipped": skipped,
        "errors": errors,
        "dryRun": dry_run,
    }


def verify_database_secrets(
    conn: sqlite3.Connection,
    secret_key: secretbox.SecretKey,
) -> dict[str, Any]:
    """Decrypt-check every known secret column without modifying data."""
    keyring = secretbox.resolve_keyring(secret_key)
    scanned = valid = 0
    errors: list[dict[str, str]] = []
    for table, column, purpose in COLUMN_TARGETS:
        try:
            rows = conn.execute(
                f"SELECT {column} FROM {table}"
                f" WHERE {column} IS NOT NULL AND {column} != ''",
            ).fetchall()
        except sqlite3.OperationalError:
            continue
        for row in rows:
            scanned += 1
            try:
                keyring.decrypt(str(row[0]), purpose=purpose)
                valid += 1
            except Exception:  # noqa: BLE001 - verification reports failures
                errors.append({
                    "table": table, "column": column,
                    "error": "decrypt_failed",
                })
    try:
        rows = conn.execute("SELECT config_json FROM app_settings").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        try:
            config = json.loads(str(row[0] or "{}"))
        except ValueError:
            continue
        obs = config.get("observability") if isinstance(config, dict) else None
        token = obs.get("secretKeyEnc") if isinstance(obs, dict) else None
        if not isinstance(token, str) or not token:
            continue
        scanned += 1
        try:
            keyring.decrypt(token, purpose="settings")
            valid += 1
        except Exception:  # noqa: BLE001
            errors.append({
                "table": "app_settings", "column": "observability.secretKeyEnc",
                "error": "decrypt_failed",
            })
    return {
        "activeKeyId": keyring.active.kid,
        "activeKeyVersion": keyring.active.version,
        "scanned": scanned,
        "valid": valid,
        "errors": errors,
    }


__all__ = [
    "COLUMN_TARGETS",
    "rotate_database_secrets",
    "verify_database_secrets",
]
