"""P0-03: model providers/models are isolated per tenant."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from polyopus.api.routers.models_api import list_models
from polyopus.config import Settings
from polyopus.domains.agents.models import Registry
from polyopus.domains.identity.service import User
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _provider(
    conn: sqlite3.Connection, tenant: str, provider_id: str, model_id: str,
    name: str, base_url: str,
) -> None:
    now = 1
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " api_key_enc, status, created_at, updated_at) VALUES"
        " (?, ?, ?, 'openai_compat', ?, '', 'authorized', ?, ?)",
        (tenant, provider_id, f"p-{tenant}", base_url, now, now),
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, is_default)"
        " VALUES (?, ?, ?, ?, 1)",
        (model_id, provider_id, name, json.dumps({})),
    )
    conn.commit()


def test_registry_resolves_only_tenant_models(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        _provider(conn, "tenant_a", "pv_a", "m_a", "model-a", "http://a/v1")
        _provider(conn, "tenant_b", "pv_b", "m_b", "model-b", "http://b/v1")

        resolved_a = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            tenant_id="tenant_a",
        ).resolve()
        resolved_b = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            tenant_id="tenant_b",
        ).resolve()
        assert (resolved_a.provider_id, resolved_a.model) == ("pv_a", "model-a")
        assert (resolved_b.provider_id, resolved_b.model) == ("pv_b", "model-b")

        # Tenant C cannot borrow A or B's provider by name or fallback.
        resolved_c = Registry(
            conn, env_base_url="", env_api_key="", env_model="",
            tenant_id="tenant_c",
        ).resolve("model-a")
        assert resolved_c.fake is True
        assert resolved_c.provider_id == "fake"
    finally:
        conn.close()


def test_models_api_lists_only_current_tenant(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        _provider(conn, "tenant_a", "pv_a", "m_a", "model-a", "http://a/v1")
        _provider(conn, "tenant_b", "pv_b", "m_b", "model-b", "http://b/v1")
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    settings=Settings(
                        env="test", model_base_url="", model_api_key="",
                        model_name="",
                    )
                )
            )
        )
        user = User(
            user_id="u_a", tenant_id="tenant_a", username="a",
            display_name="A", is_owner=True,
        )
        payload = list_models(request, user, conn)  # type: ignore[arg-type]
        names = [item["name"] for item in payload["items"]]  # type: ignore[index]
        assert names == ["model-a"]
    finally:
        conn.close()
