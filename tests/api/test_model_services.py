"""Admin model-family services: embedding / generation / voice / decision / search."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "models.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, workspace_dir=tmp_path / "ws",
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as test_client:
        test_client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        yield test_client


def test_families_catalog_settings_and_preset_configuration(client: TestClient) -> None:
    response = client.get("/api/v1/admin/model-services/embedding")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["family"] == "embedding"
    assert body["settings"] == {
        "family": "embedding", "enabled": False,
        "defaultServiceId": None, "config": {},
    }
    items = {item["providerKey"]: item for item in body["items"]}
    assert set(items) == {"onnx", "fastembed", "siliconflow", "dashscope"}
    assert items["onnx"]["configured"] is True
    assert items["onnx"]["embeddingStrategy"] == "local-hash"
    assert items["onnx"]["semantic"] is False
    assert items["fastembed"]["embeddingStrategy"] == "local-onnx"
    assert items["fastembed"]["semantic"] is True
    assert items["onnx"]["builtin"] is True
    assert items["siliconflow"]["configured"] is False

    updated = client.patch("/api/v1/admin/model-services/ms_embedding_siliconflow", json={
        "apiKey": "sk-embed-secret",
        "baseUrl": "https://embed.example.test/v1",
        "config": {
            "models": ["bge-m3", "bge-large"],
            "note": "团队向量服务",
        },
    })
    assert updated.status_code == 200, updated.text
    item = updated.json()["item"]
    assert item["configured"] is True
    assert item["hasKey"] is True
    assert item["baseUrl"] == "https://embed.example.test/v1"
    assert item["models"] == ["bge-m3", "bge-large"]
    assert item["note"] == "团队向量服务"
    assert "sk-embed-secret" not in updated.text

    saved = client.put("/api/v1/admin/model-services/embedding/settings", json={
        "enabled": True,
        "defaultServiceId": "ms_embedding_siliconflow",
        "config": {"dimension": 1024},
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["settings"]["enabled"] is True
    assert saved.json()["settings"]["defaultServiceId"] == "ms_embedding_siliconflow"
    assert saved.json()["settings"]["config"]["dimension"] == 1024

    cleared = client.delete("/api/v1/admin/model-services/ms_embedding_siliconflow")
    assert cleared.status_code == 200, cleared.text
    after = client.get("/api/v1/admin/model-services/embedding").json()
    silicon = next(
        row for row in after["items"] if row["providerKey"] == "siliconflow"
    )
    assert silicon["configured"] is False
    assert silicon["hasKey"] is False
    assert after["settings"]["defaultServiceId"] is None


def test_custom_service_create_update_settings_and_delete(client: TestClient) -> None:
    created = client.post("/api/v1/admin/model-services/generation", json={
        "name": "内部生图服务",
        "kind": "openai_compat",
        "baseUrl": "http://127.0.0.1:9000/v1",
        "apiKey": "sk-image",
        "config": {"models": ["internal-image-1"], "note": "内网"},
    })
    assert created.status_code == 201, created.text
    item = created.json()["item"]
    service_id = item["serviceId"]
    assert item["isCustom"] is True
    assert item["configured"] is True
    assert item["models"] == ["internal-image-1"]
    assert "sk-image" not in created.text

    patched = client.patch(f"/api/v1/admin/model-services/{service_id}", json={
        "name": "内部生图服务 v2",
        "config": {"models": ["internal-image-2"]},
    })
    assert patched.status_code == 200, patched.text
    assert patched.json()["item"]["name"] == "内部生图服务 v2"
    assert patched.json()["item"]["models"] == ["internal-image-2"]

    settings = client.put("/api/v1/admin/model-services/generation/settings", json={
        "enabled": True,
        "defaultServiceId": service_id,
        "config": {
            "defaultImageServiceId": service_id,
            "defaultVideoServiceId": service_id,
        },
    })
    assert settings.status_code == 200, settings.text
    assert settings.json()["settings"]["enabled"] is True

    voice = client.get("/api/v1/admin/model-services/voice_stt").json()
    browser = next(row for row in voice["items"] if row["providerKey"] == "browser")
    assert browser["builtin"] is True and browser["configured"] is True
    assert voice["settings"]["enabled"] is True

    assert client.patch("/api/v1/admin/model-services/ms_decision_laya", json={
        "enabled": True,
    }).status_code == 200
    decision = client.put("/api/v1/admin/model-services/decision/settings", json={
        "enabled": True,
        "defaultServiceId": "ms_decision_laya",
        "config": {"filterSkills": True, "filterTools": True, "filterMembers": False},
    })
    assert decision.status_code == 200
    assert decision.json()["settings"]["config"]["filterTools"] is True

    search = client.get("/api/v1/admin/model-services/search").json()
    assert {row["providerKey"] for row in search["items"]} == {
        "tavily", "brave", "deepseek", "google", "moonshot", "yuanbao",
    }

    removed = client.delete(f"/api/v1/admin/model-services/{service_id}")
    assert removed.status_code == 200
    after = client.get("/api/v1/admin/model-services/generation").json()
    assert service_id not in {row["serviceId"] for row in after["items"]}
    assert after["settings"]["defaultServiceId"] is None


def test_decision_cannot_enable_without_configured_service(client: TestClient) -> None:
    missing = client.put("/api/v1/admin/model-services/decision/settings", json={
        "enabled": True,
    })
    assert missing.status_code == 400
    unconfigured = client.put("/api/v1/admin/model-services/decision/settings", json={
        "enabled": True,
        "defaultServiceId": "ms_decision_jev",
    })
    assert unconfigured.status_code == 400


def test_model_services_validate_family_and_service(client: TestClient) -> None:
    assert client.get("/api/v1/admin/model-services/unknown").status_code == 400
    assert client.patch("/api/v1/admin/model-services/ms_missing", json={
        "name": "x",
    }).status_code == 404
    assert client.post("/api/v1/admin/model-services/embedding", json={
        "name": "坏地址", "baseUrl": "not-a-url",
    }).status_code == 400
    assert client.delete("/api/v1/admin/model-services/ms_missing").status_code == 404
