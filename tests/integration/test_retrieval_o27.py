"""O-27: memory scale budget, FTS sync, optional rerank and extraction DLQ metrics."""

from __future__ import annotations

import math
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.knowledge import rerank as rerank_module
from polyopus.domains.memory import api as memory_api
from polyopus.domains.memory import extraction_jobs
from polyopus.domains.memory import service as memory_service
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.observability import metrics, slo

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_100k_atom_recall_p95_budget_and_fts_sync(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "scale-100k.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        now = int(time.time())
        filler = "记住：日常记录填充内容编号{} " + ("说明" * 12)
        rows = [
            (
                f"ma_{index}", "default", "agent:default", "", "user", "fact",
                (
                    f"记住：部署区域匹配目标编号{index}"
                    if index % 5000 == 0 else filler.format(index)
                ),
                0.9, "active", now, "explicit_user", "{}",
                now - index, now - index,
            )
            for index in range(100_000)
        ]
        conn.executemany(
            "INSERT INTO memory_atoms"
            " (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,"
            "  confidence, status, valid_from, source, evidence_json,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()

        # Warm up: creates the derived FTS5 trigram index once for the DB.
        first = memory_service.recall(
            conn, "default", "agent:default", "部署区域在哪里", rerank=False,
        )
        assert first and "部署区域" in first[0]["text"]

        samples: list[float] = []
        for _ in range(20):
            started = time.perf_counter()
            result = memory_service.recall(
                conn, "default", "agent:default", "部署区域在哪里", rerank=False,
            )
            samples.append((time.perf_counter() - started) * 1000)
            assert result and "部署区域" in result[0]["text"]
        ordered = sorted(samples)
        p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
        assert p95 <= memory_service.MEMORY_RECALL_P95_BUDGET_MS, (
            f"p95={p95:.2f}ms > budget "
            f"{memory_service.MEMORY_RECALL_P95_BUDGET_MS}ms"
        )
        caps = memory_service.retrieval_capabilities(conn)
        assert caps["budgets"]["recallP95BudgetMs"] == (
            memory_service.MEMORY_RECALL_P95_BUDGET_MS
        )
        assert caps["budgets"]["vectorIndex"] == "fts5-trigram+bounded-scan"
        assert "rerank" in caps

        # FTS update trigger keeps the derived index in sync.
        conn.execute(
            "UPDATE memory_atoms SET text = ? WHERE atom_id = ?",
            ("记住：独角兽秘密约定只在更新后出现", "ma_99999"),
        )
        conn.commit()
        updated = memory_service.recall(
            conn, "default", "agent:default", "独角兽秘密约定", rerank=False,
        )
        assert any(item["atomId"] == "ma_99999" for item in updated)
    finally:
        conn.close()


def test_memory_search_optional_rerank_reorders_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = m.connect(tmp_path / "rerank.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        first = memory_api.create_atom(
            conn, "default", kind="fact", text="测试关键词 第一条记录",
            confidence=0.9, agent_id="*", owner_id="", by="test",
        )
        second = memory_api.create_atom(
            conn, "default", kind="fact", text="测试关键词 第二条记录",
            confidence=0.8, agent_id="*", owner_id="", by="test",
        )
        baseline = memory_api.search_atoms_with_meta(
            conn, "default", "测试关键词", limit=2, rerank=False,
        )
        assert baseline["rerank"]["applied"] is False
        baseline_ids = [item["atom"]["id"] for item in baseline["items"]]
        assert set(baseline_ids) == {first["id"], second["id"]}

        calls: list[int] = []

        def fake_rerank(query, hits, *, top_k, settings=None):
            calls.append(len(hits))
            reordered = [
                dict(hit, score=round(1.0 - index * 0.1, 4))
                for index, hit in enumerate(reversed(hits))
            ]
            return reordered[:top_k], {
                "enabled": True, "applied": True, "model": "stub-rerank",
                "reason": None, "fallback": None, "candidateCount": len(hits),
            }

        monkeypatch.setattr(rerank_module, "rerank_hits", fake_rerank)
        monkeypatch.setattr(
            rerank_module, "is_configured", lambda settings=None: True,
        )
        reranked = memory_api.search_atoms_with_meta(
            conn, "default", "测试关键词", limit=2, rerank=True,
        )
        assert reranked["rerank"]["applied"] is True
        assert calls == [len(baseline_ids)]
        assert [item["atom"]["id"] for item in reranked["items"]] == list(
            reversed(baseline_ids)
        )
        assert all(item.get("reranked") for item in reranked["items"])
        assert all(
            "rerank" in item["explanation"] for item in reranked["items"]
        )

        def failing_rerank(query, hits, *, top_k, settings=None):
            return [dict(hit) for hit in hits], {
                "enabled": True, "applied": False, "model": "stub-rerank",
                "reason": "rerank_http_500", "fallback": "lexical",
            }

        monkeypatch.setattr(rerank_module, "rerank_hits", failing_rerank)
        fallback = memory_api.search_atoms_with_meta(
            conn, "default", "测试关键词", limit=2, rerank=True,
        )
        assert fallback["rerank"]["applied"] is False
        assert [item["atom"]["id"] for item in fallback["items"]] == baseline_ids
    finally:
        conn.close()


def test_memory_extraction_dlq_metrics_and_slo_report(tmp_path: Path) -> None:
    metrics.reset()
    db = tmp_path / "dlq-metrics.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pw")
    try:
        raw = [{"role": "user", "text": "记住我喜欢简洁回答", "thread_id": "th_dlq"}]
        failed = extraction_jobs.record_failure(
            conn, "default", raw, model="stub-model",
            error_code="invalid_json", error_detail="bad json",
        )
        assert failed and failed["status"] == "failed"
        assert metrics.counter_value(
            "poly_memory_extraction_failures_total", reason="invalid_json",
        ) >= 1
        other = [{"role": "user", "text": "记住发布窗口是周四", "thread_id": "th_dlq"}]
        extraction_jobs.record_failure(
            conn, "default", other, model="stub-model",
            error_code="provider_error", error_detail="500",
        )
        extraction_jobs.record_success(conn, "default", other, model="stub-model")
        report = slo.evaluate(conn, now=int(time.time()))
        extraction = report["memoryExtraction"]
        assert extraction["failed"] == 1
        assert extraction["done"] == 1
        assert extraction["total"] == 2
        assert extraction["oldestFailedSeconds"] >= 0
    finally:
        conn.close()

    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "pw",
        }).status_code == 200
        response = client.get("/metrics")
        assert response.status_code == 200, response.text
        text = response.text
        assert 'poly_memory_extraction_failures_total{reason="invalid_json"} 1' in text
        assert 'poly_memory_extraction_failures_total{reason="provider_error"} 1' in text
        assert 'poly_memory_extraction_jobs{status="failed"} 1' in text
        assert 'poly_memory_extraction_jobs{status="done"} 1' in text
        assert "poly_memory_extraction_oldest_failed_seconds" in text
