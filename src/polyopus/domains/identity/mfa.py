"""TOTP + recovery codes (V1-03), hardened in P0-05.

TOTP secrets and recovery codes are sealed with secretbox (AES-GCM v2) when a
key is supplied; legacy plaintext rows still verify. TOTP verification records
the matched time step in ``credential_json`` and rejects replay of the same or
older step.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import struct
import time
from typing import cast

from polyopus.domains.identity.service import User
from polyopus.platform.security import secretbox

METHOD = "totp"
STEP = 30


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8))


def totp_at(secret: str, at: int, *, step: int = STEP) -> str:
    counter = int(at) // step
    digest = hmac.new(
        _decode_secret(secret), struct.pack(">Q", counter), hashlib.sha1
    ).digest()
    offset = digest[-1] & 0x0F
    code = (
        (digest[offset] & 0x7F) << 24
        | (digest[offset + 1] & 0xFF) << 16
        | (digest[offset + 2] & 0xFF) << 8
        | (digest[offset + 3] & 0xFF)
    ) % 1_000_000
    return f"{code:06d}"


def verify_totp_step(
    secret: str, code: str, *, at: int | None = None,
) -> int | None:
    """Return the matched TOTP counter step, or None."""
    ts = int(at if at is not None else time.time())
    normalized = "".join(ch for ch in str(code) if ch.isdigit())
    if len(normalized) != 6:
        return None
    current = ts // STEP
    for delta in (-1, 0, 1):
        step = current + delta
        candidate = totp_at(secret, step * STEP)
        if hmac.compare_digest(candidate, normalized):
            return step
    return None


def verify_totp(secret: str, code: str, *, at: int | None = None) -> bool:
    return verify_totp_step(secret, code, at=at) is not None


def otpauth_url(secret: str, *, user: str, issuer: str = "PolyOpus") -> str:
    return (
        f"otpauth://totp/{issuer}:{user}?secret={secret}"
        f"&issuer={issuer}&digits=6&period={STEP}"
    )


def _seal(plain: str, secret_key: str) -> str:
    if not secret_key:
        return plain
    return secretbox.encrypt(plain, secret_key, purpose="mfa")


def _open_secret(stored: str, secret_key: str) -> str:
    if secretbox.is_sealed(stored):
        return secretbox.decrypt(stored, secret_key, purpose="mfa")
    return stored  # legacy plaintext row


def enroll(
    conn: sqlite3.Connection, user: User, *, secret_key: str = "",
) -> dict[str, object]:
    secret = new_secret()
    conn.execute(
        """
        INSERT INTO user_mfa
          (user_id, method, credential_id, secret_enc, enabled, created_at)
        VALUES (?, ?, '', ?, 0, ?)
        ON CONFLICT(user_id, method, credential_id) DO UPDATE SET
          secret_enc = excluded.secret_enc,
          enabled = 0,
          recovery_codes_enc = NULL,
          credential_json = NULL
        """,
        (user.user_id, METHOD, _seal(secret, secret_key), int(time.time())),
    )
    conn.commit()
    return {
        "secret": secret,
        "otpauthUrl": otpauth_url(secret, user=user.username),
    }


def _row(conn: sqlite3.Connection, user_id: str) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        "SELECT * FROM user_mfa WHERE user_id = ? AND method = ? "
        "AND credential_id = ''",
        (user_id, METHOD),
    ).fetchone())


def is_enabled(conn: sqlite3.Connection, user: User) -> bool:
    row = _row(conn, user.user_id)
    return row is not None and bool(row["enabled"])


def _new_recovery_codes() -> list[str]:
    return [secrets.token_hex(4) for _ in range(8)]


def confirm_enrollment(
    conn: sqlite3.Connection, user: User, code: str, *, secret_key: str = "",
) -> list[str]:
    row = _row(conn, user.user_id)
    if row is None or not row["secret_enc"]:
        raise ValueError("not enrolled")
    try:
        plain = _open_secret(str(row["secret_enc"]), secret_key)
    except ValueError as exc:
        raise ValueError("secret unreadable") from exc
    if not verify_totp(plain, code):
        raise ValueError("bad code")
    recovery = _new_recovery_codes()
    seal = _seal(json.dumps(recovery), secret_key)
    conn.execute(
        "UPDATE user_mfa SET enabled = 1, recovery_codes_enc = ?, last_used_at = ?,"
        " credential_json = NULL WHERE user_id = ? AND method = ? AND credential_id = ''",
        (seal, int(time.time()), user.user_id, METHOD),
    )
    conn.commit()
    return recovery


def _last_used_step(row: sqlite3.Row) -> int | None:
    try:
        data = json.loads(str(row["credential_json"] or "{}"))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("last_step")
    return int(value) if isinstance(value, int) else None


def verify_code(
    conn: sqlite3.Connection, user: User, code: str, *, secret_key: str = "",
) -> bool:
    row = _row(conn, user.user_id)
    if row is None or not row["enabled"] or not row["secret_enc"]:
        return True  # MFA not enabled: nothing to verify
    try:
        secret = _open_secret(str(row["secret_enc"]), secret_key)
    except ValueError:
        return False
    step = verify_totp_step(secret, code)
    if step is not None:
        last_step = _last_used_step(row)
        if last_step is not None and step <= last_step:
            return False  # replay of an already-used 30s window
        try:
            parsed = json.loads(str(row["credential_json"] or "{}"))
            credential_json = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            credential_json = {}
        credential_json["last_step"] = step
        conn.execute(
            "UPDATE user_mfa SET last_used_at = ?, credential_json = ?"
            " WHERE user_id = ? AND method = ? AND credential_id = ''",
            (
                int(time.time()), json.dumps(credential_json),
                user.user_id, METHOD,
            ),
        )
        conn.commit()
        return True
    try:
        stored = str(row["recovery_codes_enc"] or "[]")
        if secretbox.is_sealed(stored):
            stored = secretbox.decrypt(stored, secret_key, purpose="mfa")
        codes = [str(c) for c in json.loads(stored)]
    except (ValueError, TypeError):
        return False
    candidate = str(code).strip().lower()
    if candidate in codes:
        codes.remove(candidate)
        conn.execute(
            "UPDATE user_mfa SET recovery_codes_enc = ? WHERE user_id = ? "
            "AND method = ? AND credential_id = ''",
            (_seal(json.dumps(codes), secret_key), user.user_id, METHOD),
        )
        conn.commit()
        return True
    return False


def disable(conn: sqlite3.Connection, user: User) -> None:
    conn.execute(
        "UPDATE user_mfa SET enabled = 0, recovery_codes_enc = NULL,"
        " credential_json = NULL"
        " WHERE user_id = ? AND method = ? AND credential_id = ''",
        (user.user_id, METHOD),
    )
    conn.commit()


__all__ = [
    "confirm_enrollment",
    "disable",
    "enroll",
    "is_enabled",
    "new_secret",
    "otpauth_url",
    "totp_at",
    "verify_code",
    "verify_totp",
    "verify_totp_step",
]
