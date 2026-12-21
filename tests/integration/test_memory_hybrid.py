"""D-05: hybrid memory recall, explainable scores, extraction DLQ and quality probes."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains import memory as mem
from polyopus.domains.memory import extractor
from polyopus.kernel.models.gateway import FinishDelta, ModelCaps, TextDelta
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _memory_vector(text: str, dimension: int = 3) -> list[float]:
    vector = [0.0] * max(1, dimension)
    if any(token in text for token in ("结论", "回复", "答复", "说话方式", "语体")):
        vector[0] = 1.0
    elif any(token in text for token in ("部署", "发布", "窗口", "机房")):
        vector[min(1, len(vector) - 1)] = 1.0
    else:
        vector[-1] = 1.0
    return vector


class _MemoryEmbeddingStub(BaseHTTPRequestHandler):
    state: dict[str, Any] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        if not self.path.endswith("/embeddings"):
            self.send_response(404)
            self.end_headers()
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
            inputs = payload.get("input") or []
        except (ValueError, UnicodeDecodeError):
            inputs = []
        dimension = int(self.state.get("dimension", 3))
        data = [
            {"index": index, "embedding": _memory_vector(str(text), dimension)}
            for index, text in enumerate(inputs)
        ]
        body = json.dumps({"data": data}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def _embedding_server(state: dict[str, Any]) -> Iterator[str]:
    handler = type("Handler", (_MemoryEmbeddingStub,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _client(tmp_path: Path) -> Iterator[tuple[TestClient, Path, str]]:
    db = tmp_path / "memory-hybrid.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        workspace_dir=tmp_path / "ws",
    )
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        assert login.status_code == 200, login.text
        yield client, db, str(login.json()["user"]["userId"])


def _configure_embedding(client: TestClient, base_url: str) -> None:
    configured = client.patch(
        "/api/v1/admin/model-services/ms_embedding_siliconflow",
        json={"apiKey": "sk-test", "baseUrl": base_url},
    )
    assert configured.status_code == 200, configured.text
    saved = client.put("/api/v1/admin/model-services/embedding/settings", json={
        "enabled": True,
        "defaultServiceId": "ms_embedding_siliconflow",
    })
    assert saved.status_code == 200, saved.text


def test_hybrid_recall_and_explainable_scores(tmp_path: Path) -> None:
    state: dict[str, Any] = {"dimension": 3}
    with _embedding_server(state) as base_url, _client(tmp_path) as (client, db, owner_id):
        _configure_embedding(client, base_url)
        first = client.post("/api/v1/memories", json={
            "kind": "preference", "text": "回复请先给结论，不要铺垫",
            "confidence": 0.9,
        })
        assert first.status_code == 201, first.text
        second = client.post("/api/v1/memories", json={
            "kind": "fact", "text": "发布窗口是周四", "confidence": 0.9,
        })
        assert second.status_code == 201, second.text

        # Pure semantic query: no lexical overlap with the target memory.
        searched = client.get(
            "/api/v1/memories/search", params={"q": "说话方式"},
        )
        assert searched.status_code == 200, searched.text
        body = searched.json()
        retrieval = body["retrieval"]
        assert retrieval["mode"] == "hybrid"
        assert retrieval["label"] == "混合召回"
        assert retrieval["semantic"] is True
        assert retrieval["vector"] is True and retrieval["bm25"] is True
        assert retrieval["weights"] == {
            "lexical": 0.45, "vector": 0.35,
            "recency": 0.10, "confidence": 0.10,
        }
        assert body["items"]
        hit = body["items"][0]
        assert hit["atom"]["text"] == "回复请先给结论，不要铺垫"
        assert 0 < hit["score"] <= 1
        assert hit["source"] == "explicit_user"
        assert "by" in hit["evidence"]
        explanation = hit["explanation"]
        assert explanation["mode"] == "hybrid"
        assert explanation["components"]["vector"]["score"] > 0.9
        assert explanation["components"]["vector"]["available"] is True
        assert explanation["components"]["lexical"]["score"] == 0
        assert explanation["weights"] == {
            "lexical": 0.45, "vector": 0.35,
            "recency": 0.10, "confidence": 0.10,
        }
        assert abs(explanation["total"] - hit["score"]) < 1e-3

        summary = client.get("/api/v1/memories/summary")
        assert summary.json()["retrieval"]["mode"] == "hybrid"

        conn = m.connect(db)
        try:
            recalled = mem.recall(
                conn, "default", "agent:default", "说话方式",
                owner_id=owner_id,
            )
            assert recalled
            assert recalled[0]["atomId"] == first.json()["id"]
            assert recalled[0]["retrievalMode"] == "hybrid"
            assert recalled[0]["explanation"]["components"]["vector"]["score"] > 0.9
        finally:
            conn.close()

        # Recency weighting: same semantic vector/confidence, newer wins.
        old = client.post("/api/v1/memories", json={
            "kind": "preference", "text": "答复要保持简洁", "confidence": 0.9,
        })
        assert old.status_code == 201, old.text
        new = client.post("/api/v1/memories", json={
            "kind": "preference", "text": "回复应直给结论", "confidence": 0.9,
        })
        assert new.status_code == 201, new.text
        old_id = old.json()["id"]
        conn = m.connect(db)
        try:
            conn.execute(
                "UPDATE memory_atoms SET updated_at = ? WHERE atom_id = ?",
                (int(time.time()) - 120 * 86400, old_id),
            )
            conn.commit()
        finally:
            conn.close()
        ranked = client.get(
            "/api/v1/memories/search", params={"q": "说话方式"},
        ).json()["items"]
        scores = {item["atom"]["id"]: item for item in ranked}
        assert new.json()["id"] in scores and old_id in scores
        assert scores[new.json()["id"]]["score"] > scores[old_id]["score"]
        assert scores[old_id]["explanation"]["components"]["recency"]["ageDays"] >= 119


def test_extraction_failure_dlq_list_and_retry_is_idempotent(tmp_path: Path) -> None:
    with _client(tmp_path) as (client, db, owner_id):
        thread = client.post("/api/v1/threads", json={"title": "提取失败会话"})
        assert thread.status_code == 201, thread.text
        thread_id = thread.json()["threadId"]
        conn = m.connect(db)
        try:
            now = int(time.time())
            raw_payload = {
                "thread_id": thread_id, "turn_id": "tu_fail",
                "role": "user", "text": "记住：我喜欢回答先给结论",
                "owner_id": owner_id,
            }
            conn.execute(
                "INSERT INTO memory_events"
                " (event_id, tenant_id, atom_id, kind, payload_json, created_at)"
                " VALUES ('me_raw_fail', 'default', ?, 'raw', ?, ?)",
                (
                    f"raw:{thread_id}",
                    json.dumps(raw_payload, ensure_ascii=False), now,
                ),
            )
            conn.commit()

            class InvalidJsonGateway:
                def capabilities(self, model: str) -> ModelCaps:
                    return ModelCaps()

                async def stream(self, req: object):  # type: ignore[no-untyped-def]
                    yield TextDelta(text="not json")
                    yield FinishDelta(reason="stop")

            class ResolvedInvalid:
                gateway = InvalidJsonGateway()
                model = "stub-model"
                fake = False

            original_registry = extractor.Registry
            extractor.Registry = lambda *_a, **_k: type("R", (), {
                "resolve": lambda self, _hint: ResolvedInvalid(),
            })()
            try:
                result = asyncio.run(extractor.extract_with_model(
                    conn,
                    [{**raw_payload, "_event_id": "me_raw_fail"}],
                    model_hint="stub-model", tenant_id="default",
                ))
            finally:
                extractor.Registry = original_registry
            assert result is None
        finally:
            conn.close()

        listed = client.get("/api/v1/memories/extraction-jobs")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["stats"]["failed"] == 1
        job = body["items"][0]
        assert job["status"] == "failed"
        assert job["errorCode"] == "invalid_json"
        assert job["model"] == "stub-model"
        assert job["threadId"] == thread_id
        assert job["rawEventIds"] == ["me_raw_fail"]
        assert job["ownerId"] == owner_id

        payload = json.dumps({
            "items": [{
                "kind": "preference", "text": "回答先给结论", "confidence": 0.9,
            }],
        }, ensure_ascii=False)

        class ValidGateway:
            def capabilities(self, model: str) -> ModelCaps:
                return ModelCaps()

            async def stream(self, req: object):  # type: ignore[no-untyped-def]
                yield TextDelta(text=payload)
                yield FinishDelta(reason="stop")

        class ResolvedValid:
            gateway = ValidGateway()
            model = "stub-model"
            fake = False

        original_registry = extractor.Registry
        extractor.Registry = lambda *_a, **_k: type("R", (), {
            "resolve": lambda self, _hint: ResolvedValid(),
        })()
        try:
            retried = client.post(
                f"/api/v1/memories/extraction-jobs/{job['jobId']}/retry",
            )
            assert retried.status_code == 200, retried.text
            assert retried.json()["status"] == "done"
            assert retried.json()["errorCode"] is None
            again = client.post(
                f"/api/v1/memories/extraction-jobs/{job['jobId']}/retry",
            )
            assert again.status_code == 200, again.text
            assert again.json()["status"] == "done"
        finally:
            extractor.Registry = original_registry

        conn = m.connect(db)
        try:
            atoms = conn.execute(
                "SELECT text, status FROM memory_atoms WHERE status = 'active'",
            ).fetchall()
            assert [(row["text"], row["status"]) for row in atoms] == [
                ("回答先给结论", "active"),
            ]
            raw = conn.execute(
                "SELECT payload_json FROM memory_events WHERE event_id = 'me_raw_fail'",
            ).fetchone()
            assert raw is not None
            assert json.loads(raw["payload_json"]).get("processed_at")
        finally:
            conn.close()


def test_memory_metrics_endpoint(tmp_path: Path) -> None:
    with _client(tmp_path) as (client, _db, _owner_id):
        created = client.post("/api/v1/memories", json={
            "kind": "fact", "text": "记住：发布窗口是周三", "confidence": 0.9,
        })
        assert created.status_code == 201, created.text
        response = client.get(
            "/api/v1/admin/memory-metrics",
            params={"probe": ["发布窗口|发布窗口是周三"]},
        )
        assert response.status_code == 200, response.text
        metrics = response.json()
        assert metrics["total"] == 1
        assert metrics["active"] == 1
        assert metrics["conflictCount"] == 0
        assert metrics["staleCount"] == 0
        assert metrics["pollutionCount"] == 0
        assert metrics["retrieval"]["mode"] == "keyword"
        assert metrics["probe"] == {"total": 1, "hits": 1, "hitRate": 1.0}

        invalid = client.get(
            "/api/v1/admin/memory-metrics", params={"probe": ["no-separator"]},
        )
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "VALIDATION_FAILED"


def test_quality_metrics_probe_conflict_stale_and_pollution(
    tmp_path: Path,
) -> None:
    db = tmp_path / "memory-metrics.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    now = int(time.time())
    for atom_id, text, status, updated_at in (
        ("ma_good", "记住：发布窗口是周三", "active", now),
        ("ma_stale", "记住：部署在 ap-southeast-1", "active", now - 120 * 86400),
        ("ma_conflict", "记住：发布窗口是周四", "pending_review", now),
    ):
        conn.execute(
            "INSERT INTO memory_atoms"
            " (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,"
            "  confidence, status, valid_from, source, evidence_json,"
            "  created_at, updated_at)"
            " VALUES (?, 'default', 'agent:default', '', 'user', 'fact', ?,"
            "  0.9, ?, ?, 'explicit_user', '{}', ?, ?)",
            (atom_id, text, status, now, updated_at, updated_at),
        )
    # Simulate a polluted active row bypassing the capture screen.
    conn.execute(
        "INSERT INTO memory_atoms"
        " (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,"
        "  confidence, status, valid_from, source, evidence_json,"
        "  created_at, updated_at)"
        " VALUES ('ma_bad', 'default', 'agent:default', '', 'user', 'fact',"
        "  '记住密码: hunter2secret', 0.9, 'active', ?, 'explicit_user',"
        "  '{}', ?, ?)",
        (now, now, now),
    )
    conn.commit()

    metrics = mem.quality_metrics(
        conn, "default", agent_id="agent:default",
        probes=[("发布窗口", "发布窗口")],
    )
    assert metrics["active"] == 3
    assert metrics["conflictCount"] == 1
    assert metrics["conflictRate"] > 0
    assert metrics["staleCount"] == 1
    assert metrics["staleRate"] > 0
    assert metrics["pollutionCount"] == 1
    assert metrics["pollutionRate"] > 0
    assert metrics["probe"]["hitRate"] == 1.0
    assert metrics["retrieval"]["mode"] == "keyword"
    conn.close()
