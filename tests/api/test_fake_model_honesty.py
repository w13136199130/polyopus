"""P2-01: FakeModel is an explicit dev/test-only switch; production fails honest."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings, validate_runtime_settings
from polyopus.domains.agents.models import Registry
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _db(tmp_path: Path) -> Path:
    db = tmp_path / "fake.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    return db


def _client(db: Path, settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        assert login.status_code == 200, login.text
        token = str(login.json()["accessToken"])
        client.headers.update({"Authorization": f"Bearer {token}"})
        yield client


def test_validate_rejects_fake_model_switch_in_production() -> None:
    with pytest.raises(RuntimeError, match="POLY_ALLOW_FAKE_MODEL"):
        validate_runtime_settings(Settings(
            env="production", secret_key="a-strong-production-secret",
            allow_fake_model=True,
        ))
    # dev/test may explicitly opt in
    validate_runtime_settings(Settings(
        env="dev", secret_key="s", allow_fake_model=True,
    ))


def test_registry_requires_explicit_dev_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = m.connect(tmp_path / "registry.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        monkeypatch.delenv("POLY_ENV", raising=False)
        disabled = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            allow_fake_model=False,
        )
        with pytest.raises(AppError) as exc:
            disabled.resolve()
        assert exc.value.normalized_code() == "MODEL_NOT_CONFIGURED"
        status, detail = disabled.probe()
        assert status == "FAIL"
        assert "MODEL_NOT_CONFIGURED" in detail

        # Unset POLY_ENV is production: even an explicit switch cannot enable
        # FakeModel until dev/test is explicitly selected.
        unset = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            allow_fake_model=True,
        )
        with pytest.raises(AppError) as unset_exc:
            unset.resolve()
        assert unset_exc.value.normalized_code() == "MODEL_NOT_CONFIGURED"

        monkeypatch.setenv("POLY_ENV", "test")
        enabled = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            allow_fake_model=True,
        )
        resolved = enabled.resolve()
        assert resolved.fake is True
        assert enabled.probe()[0] == "WARN"

        # even an explicit switch cannot enable FakeModel outside dev/test
        monkeypatch.setenv("POLY_ENV", "production")
        prod = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            allow_fake_model=True,
        )
        with pytest.raises(AppError) as prod_exc:
            prod.resolve()
        assert prod_exc.value.normalized_code() == "MODEL_NOT_CONFIGURED"
    finally:
        conn.close()


def test_production_without_provider_reports_none_and_blocks_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_ENV", "production")
    monkeypatch.delenv("POLY_ALLOW_FAKE_MODEL", raising=False)
    db = _db(tmp_path)
    settings = Settings(
        env="production",
        secret_key="a-strong-production-secret",
        allow_fake_model=False,
        embedded_worker=False,
        db_path=db,
        workspace_dir=tmp_path / "ws",
    )
    for client in _client(db, settings):
        models = client.get("/api/v1/models")
        assert models.status_code == 200, models.text
        assert models.json()["source"] == "none"
        assert models.json()["items"] == []

        admin_settings = client.get("/api/v1/admin/settings")
        assert admin_settings.status_code == 200, admin_settings.text
        assert admin_settings.json()["modelSource"] == "none"
        assert admin_settings.json()["modelConfigured"] is False

        providers = client.get("/api/v1/admin/providers")
        assert providers.status_code == 200
        assert "MODEL_NOT_CONFIGURED" in providers.json()["env"]["note"]

        thread = client.post("/api/v1/threads", json={"title": "prod"})
        assert thread.status_code == 201, thread.text
        thread_id = thread.json()["threadId"]
        turn = client.post(
            f"/api/v1/threads/{thread_id}/turns",
            json={"content": "hello"},
        )
        assert turn.status_code == 503, turn.text
        assert turn.json()["error"]["code"] == "MODEL_NOT_CONFIGURED"


def test_dev_explicit_fake_is_marked_in_models_and_settings(tmp_path: Path) -> None:
    db = _db(tmp_path)
    settings = Settings(
        env="dev",
        secret_key="s",
        allow_fake_model=True,
        embedded_worker=False,
        db_path=db,
        workspace_dir=tmp_path / "ws",
    )
    for client in _client(db, settings):
        models = client.get("/api/v1/models")
        assert models.status_code == 200, models.text
        assert models.json()["source"] == "fake"
        assert models.json()["defaultModel"] == "fake"

        admin_settings = client.get("/api/v1/admin/settings")
        assert admin_settings.json()["modelSource"] == "fake"
        assert admin_settings.json()["modelConfigured"] is False

        providers = client.get("/api/v1/admin/providers")
        assert "FakeModel" in providers.json()["env"]["note"]
