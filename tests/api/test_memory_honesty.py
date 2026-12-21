"""P2-03: memory recall/search disclose keyword mode, real scores; extractor fallbacks audited."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.kernel.models.gateway import FinishDelta, ModelCaps, TextDelta
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient, str]]:
    db = tmp_path / "memory-honesty.db"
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
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        assert login.status_code == 200, login.text
        yield db, client, str(login.json()["user"]["userId"])


def test_memory_retrieval_metadata_and_real_search_scores(
    env: tuple[Path, TestClient, str],
) -> None:
    db, client, owner_id = env
    first = client.post("/api/v1/memories", json={
        "kind": "preference", "text": "简洁回答示例一", "confidence": 1.0,
    })
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/memories", json={
        "kind": "preference", "text": "简洁回答示例二", "confidence": 0.5,
    })
    assert second.status_code == 201, second.text

    searched = client.get("/api/v1/memories/search", params={"q": "简洁回答"})
    assert searched.status_code == 200, searched.text
    body = searched.json()
    retrieval = body["retrieval"]
    assert retrieval["mode"] == "keyword"
    assert retrieval["label"] == "关键词召回"
    assert retrieval["semantic"] is False
    assert retrieval["vector"] is False
    assert retrieval["bm25"] is False
    assert retrieval["hybrid"] is False
    assert "字符" in retrieval["description"] and "二元组" in retrieval["scoring"]
    items = body["items"]
    assert len(items) == 2
    assert all(0 < item["score"] <= 1.0 for item in items)
    assert items[0]["score"] > items[1]["score"]
    assert items[0]["atom"]["id"] == first.json()["id"]
    explanation = items[0]["explanation"]
    assert explanation["mode"] == "keyword"
    assert explanation["components"]["lexical"]["weight"] > 0
    assert explanation["components"]["confidence"]["score"] == 1.0
    assert set(explanation["weights"]) == {
        "lexical", "vector", "recency", "confidence",
    }

    summary = client.get("/api/v1/memories/summary")
    assert summary.status_code == 200, summary.text
    assert summary.json()["retrieval"]["mode"] == "keyword"
    assert summary.json()["retrieval"]["label"] == "关键词召回"

    from polyopus.domains.memory import service as memory_service

    conn = m.connect(db)
    try:
        recalled = memory_service.recall(
            conn, "default", "agent:default", "简洁回答", owner_id=owner_id,
        )
    finally:
        conn.close()
    assert recalled
    assert all(item["retrievalMode"] == "keyword" for item in recalled)
    assert all(isinstance(item["score"], (int, float)) for item in recalled)


def test_model_extraction_fallback_is_audited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from polyopus.domains.memory import extractor

    conn = m.connect(tmp_path / "extract-audit.db")
    m.apply(conn, m.discover(MIGRATIONS))
    raw = [{
        "role": "user", "text": "记住：我喜欢简洁回答", "thread_id": "th_mem",
    }]
    try:
        class InvalidJsonGateway:
            def capabilities(self, model: str) -> ModelCaps:
                return ModelCaps()

            async def stream(self, req: object):  # type: ignore[no-untyped-def]
                yield TextDelta(text="not json")
                yield FinishDelta(reason="stop")

        class ResolvedStub:
            gateway = InvalidJsonGateway()
            model = "stub-model"
            fake = False

        class RegistryStub:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            def resolve(self, _hint: str | None = None) -> ResolvedStub:
                return ResolvedStub()

        monkeypatch.setattr(extractor, "Registry", RegistryStub)
        result = asyncio.run(extractor.extract_with_model(
            conn, raw, model_hint="stub-model", tenant_id="default",
        ))
        assert result is None
        row = conn.execute(
            "SELECT action, result, detail_json FROM audit_log"
            " WHERE action = 'memory.extract_fallback' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        assert row["result"] == "failed"
        detail = json.loads(row["detail_json"])
        assert detail["reason"] == "invalid_json"
        assert detail["threadId"] == "th_mem"

        class MissingRegistry:
            def __init__(self, *_args: object, **_kwargs: object) -> None:
                pass

            def resolve(self, _hint: str | None = None) -> object:
                raise AppError("MODEL_NOT_CONFIGURED")

        monkeypatch.setattr(extractor, "Registry", MissingRegistry)
        result = asyncio.run(extractor.extract_with_model(
            conn, raw, model_hint="missing-model", tenant_id="default",
        ))
        assert result is None
        detail = json.loads(conn.execute(
            "SELECT detail_json FROM audit_log"
            " WHERE action = 'memory.extract_fallback' ORDER BY id DESC LIMIT 1"
        ).fetchone()["detail_json"])
        assert detail["reason"] == "model_not_configured"
    finally:
        conn.close()
