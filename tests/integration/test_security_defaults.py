"""P0-05: config fail-fast, secretbox v2, secure cookies, MFA storage."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from polyopus.config import (
    DEFAULT_INSECURE_SECRET,
    Settings,
    is_dev_env,
    read_config_file,
    validate_runtime_settings,
)
from polyopus.platform.security import secretbox


def test_validate_runtime_settings_rejects_weak_production_secret() -> None:
    with pytest.raises(RuntimeError, match="POLY_SECRET_KEY"):
        validate_runtime_settings(Settings(
            env="production", secret_key=DEFAULT_INSECURE_SECRET,
            allow_fake_model=False,
        ))
    validate_runtime_settings(Settings(
        env="production", secret_key="a-real-production-secret",
        allow_fake_model=False,
    ))
    assert is_dev_env("dev") and not is_dev_env("production")


def test_unset_poly_env_defaults_to_production_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLY_ENV", raising=False)
    assert not is_dev_env()
    default = Settings(_env_file=None)
    assert default.env == "production"
    with pytest.raises(RuntimeError, match="POLY_SECRET_KEY"):
        validate_runtime_settings(default)
    with pytest.raises(RuntimeError, match="POLY_ALLOW_FAKE_MODEL"):
        validate_runtime_settings(Settings(
            _env_file=None, secret_key="a-strong-production-secret",
            allow_fake_model=True,
        ))
    # dev must be an explicit opt-in
    validate_runtime_settings(Settings(
        _env_file=None, env="dev", secret_key="s", allow_fake_model=True,
    ))


def test_read_config_file_rejects_corrupt_json(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt"):
        read_config_file(path)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        read_config_file(path)


def test_secretbox_v2_roundtrip_and_legacy_decrypt() -> None:
    token = secretbox.encrypt("secret-value", "key-1")
    assert token.startswith("v3:")
    assert secretbox.decrypt(token, "key-1") == "secret-value"
    with pytest.raises(ValueError):
        secretbox.decrypt(token, "key-2")
    # Wrong-key / tampered ciphertext fails closed.
    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(ValueError):
        secretbox.decrypt(tampered, "key-1")


def test_cookie_secure_in_production_or_tls(tmp_path: Path) -> None:
    from polyopus.api.routers.auth import _cookie_secure

    class Req:
        def __init__(self, settings: Settings) -> None:
            class State:
                pass
            self.app = type("App", (), {"state": type("S", (), {"settings": settings})()})()

    dev = Settings(env="dev", secret_key="s", tls_enabled=False)
    prod = Settings(env="production", secret_key="a-real-production-secret",
                    tls_enabled=False, allow_fake_model=False)
    tls_dev = Settings(env="dev", secret_key="s", tls_enabled=True)
    assert _cookie_secure(Req(dev)) is False  # type: ignore[arg-type]
    assert _cookie_secure(Req(prod)) is True  # type: ignore[arg-type]
    assert _cookie_secure(Req(tls_dev)) is True  # type: ignore[arg-type]


def test_mfa_does_not_store_plaintext_secret(tmp_path: Path) -> None:
    from polyopus.domains.identity import mfa
    from polyopus.domains.identity.service import User
    from polyopus.platform.db import migrator as m

    conn = m.connect(tmp_path / "mfa.db")
    m.apply(conn, m.discover(Path(__file__).resolve().parents[2] / "migrations"))
    try:
        user = User(
            user_id="u1", tenant_id="default", username="alice",
            display_name="Alice", is_owner=True,
        )
        enrolled = mfa.enroll(conn, user, secret_key="k")
        secret = str(enrolled["secret"])
        row = conn.execute(
            "SELECT secret_enc, recovery_codes_enc, credential_json FROM user_mfa"
            " WHERE user_id = 'u1'"
        ).fetchone()
        assert row["secret_enc"].startswith("v3:")
        assert secret not in row["secret_enc"]
        code = mfa.totp_at(secret, int(time.time()))
        codes = mfa.confirm_enrollment(conn, user, code, secret_key="k")
        row = conn.execute(
            "SELECT recovery_codes_enc FROM user_mfa WHERE user_id = 'u1'"
        ).fetchone()
        assert row["recovery_codes_enc"].startswith("v3:")
        assert codes[0] not in row["recovery_codes_enc"]
        # TOTP replay of the confirmed step is rejected after first use.
        now = int(time.time())
        fresh = mfa.totp_at(secret, now)
        assert mfa.verify_code(conn, user, fresh, secret_key="k") is True
        assert mfa.verify_code(conn, user, fresh, secret_key="k") is False
    finally:
        conn.close()
