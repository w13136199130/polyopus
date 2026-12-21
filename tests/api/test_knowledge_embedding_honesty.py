"""P2-02: local embedding is honestly labelled local-hash (non-semantic)."""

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
    db = tmp_path / "kb-embed.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db,
        secret_key="s",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        embedded_worker=False,
        workspace_dir=tmp_path / "ws",
    )
    with TestClient(create_app(settings)) as test_client:
        login = test_client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        assert login.status_code == 200, login.text
        yield test_client


def test_embedding_catalog_labels_local_hash_and_remote_semantic(
    client: TestClient,
) -> None:
    catalog = client.get("/api/v1/admin/model-services/embedding")
    assert catalog.status_code == 200, catalog.text
    items = {row["providerKey"]: row for row in catalog.json()["items"]}
    local = items["onnx"]
    assert local["embeddingStrategy"] == "local-hash"
    assert local["semantic"] is False
    assert "非语义" in local["name"] or "非语义" in local["description"]
    assert "ONNX 向量模型" not in local["description"]

    remote = items["siliconflow"]
    assert remote["embeddingStrategy"] == "remote"
    assert remote["semantic"] is True

    enabled = client.patch(
        "/api/v1/admin/model-services/ms_embedding_onnx",
        json={"enabled": True},
    )
    assert enabled.status_code == 200, enabled.text
    probed = client.post(
        "/api/v1/admin/model-services/ms_embedding_onnx/test",
        json={"input": "备份保留七份"},
    )
    assert probed.status_code == 200, probed.text
    body = probed.json()
    assert body["ok"] is True
    assert body["embeddingStrategy"] == "local-hash"
    assert body["semantic"] is False
    assert "非语义" in body["detail"]


def test_knowledge_capabilities_and_search_mark_local_hash_non_semantic(
    client: TestClient,
) -> None:
    enabled = client.patch(
        "/api/v1/admin/model-services/ms_embedding_onnx",
        json={"enabled": True},
    )
    assert enabled.status_code == 200, enabled.text
    saved = client.put(
        "/api/v1/admin/model-services/embedding/settings",
        json={"enabled": True, "defaultServiceId": "ms_embedding_onnx"},
    )
    assert saved.status_code == 200, saved.text

    kb_id = client.post("/api/v1/knowledge-bases", json={"name": "本地哈希库"}).json()["kbId"]
    upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
        "filename": "ops.md",
        "content": "# 运维\n## 备份\n每天备份，保留七份。\n",
    })
    assert upload.status_code == 201, upload.text

    listing = client.get("/api/v1/knowledge-bases").json()["retrieval"]
    assert listing["embeddingConfigured"] is True
    assert listing["embeddingStrategy"] == "local-hash"
    assert listing["embeddingSemantic"] is False
    assert "非语义" in listing["notes"]["dense"]
    assert "非语义" in listing["notes"]["hybrid"]

    # auto must not silently treat the local hash as semantic retrieval
    auto = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份", "mode": "auto",
    })
    assert auto.status_code == 200, auto.text
    assert auto.json()["mode"] == "lexical"

    dense = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份", "mode": "dense",
    })
    assert dense.status_code == 200, dense.text
    dense_body = dense.json()
    assert dense_body["embedding"]["strategy"] == "local-hash"
    assert dense_body["embedding"]["semantic"] is False

    hybrid = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
        "query": "备份保留几份", "mode": "hybrid",
    })
    assert hybrid.status_code == 200, hybrid.text
    assert hybrid.json()["embedding"]["strategy"] == "local-hash"
    assert hybrid.json()["embedding"]["semantic"] is False
