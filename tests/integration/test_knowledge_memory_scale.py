"""LV2-06: OCR/rerank gates, golden eval, and memory scale budgets."""

from __future__ import annotations

import base64
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from polyopus.domains import knowledge as kb
from polyopus.domains.knowledge import extract, ocr, rerank
from polyopus.domains.memory import api as memory_api
from polyopus.domains.memory import extractor
from polyopus.domains.memory import probes as probe_catalog
from polyopus.domains.memory import service as memory_service
from polyopus.domains.models import runtime
from polyopus.eval import harness, knowledge_golden
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "scale.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _minimal_pdf(content: bytes) -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            b" /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        (
            f"<< /Length {len(content)} >>\nstream\n".encode("ascii")
            + content + b"\nendstream"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode("ascii")
    )
    out.extend(f"startxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _scanned_pdf() -> bytes:
    return _minimal_pdf(b"BT /F1 12 Tf 72 720 Td ET")


@contextmanager
def _server(handler: type[BaseHTTPRequestHandler], state: dict[str, Any]) -> Iterator[str]:
    bound = type("Bound", (handler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), bound)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class _OcrStub(BaseHTTPRequestHandler):
    state: dict[str, Any] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.state["calls"] = int(self.state.get("calls", 0)) + 1
        self.state["lastFilename"] = payload.get("filename")
        self.state["lastAuth"] = self.headers.get("Authorization")
        status = int(self.state.get("status", 200))
        raw = json.dumps({"text": self.state.get("text", "")}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _RerankStub(BaseHTTPRequestHandler):
    state: dict[str, Any] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.state["calls"] = int(self.state.get("calls", 0)) + 1
        self.state["payload"] = payload
        status = int(self.state.get("status", 200))
        documents = payload.get("documents") or []
        if status != 200:
            body = b'{"error":"boom"}'
        else:
            results = [
                {"index": index, "relevance_score": round(0.1 * (index + 1), 4)}
                for index in range(len(documents))
            ]
            body = json.dumps({"results": results}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _env_for(monkeypatch: pytest.MonkeyPatch, url: str, *, kind: str) -> None:
    if kind == "ocr":
        monkeypatch.setenv("POLY_OCR_BACKEND", "remote")
        monkeypatch.setenv("POLY_OCR_REMOTE_URL", url)
    else:
        monkeypatch.setenv("POLY_RERANK_URL", url)


def test_ocr_remote_backend_ingests_scanned_pdf(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, Any] = {
        "text": "扫描件备份策略：每天凌晨两点全量备份，保留最近七份。",
    }
    with _server(_OcrStub, state) as base_url:
        _env_for(monkeypatch, base_url + "/ocr", kind="ocr")
        monkeypatch.setenv("POLY_OCR_REMOTE_API_KEY", "ocr-secret")
        status = ocr.backend_status()
        assert status["available"] is True
        assert status["backend"] == "remote"
        assert extract.parse_document("scan.pdf", content_base64=base64.b64encode(
            _scanned_pdf(),
        ).decode("ascii")).ocr_used is True
        kb_id = kb.create_kb(conn, "扫描库")
        doc_id = kb.ingest_document(
            conn, kb_id, "scan.pdf",
            content_base64=base64.b64encode(_scanned_pdf()).decode("ascii"),
        )
        preview = kb.preview_doc(conn, doc_id, limit=5)
        assert any("扫描件备份策略" in chunk["content"] for chunk in preview["chunks"])
        found = kb.search(conn, kb_id, "扫描件备份策略保留几份")
        assert found["status"] == "ok"
        assert "七份" in found["hits"][0]["content"]
        caps = kb.retrieval_capabilities(conn)
        assert caps["ocr"]["available"] is True
        assert caps["ocr"]["remoteConfigured"] is True
    assert state["calls"] >= 2
    assert state["lastAuth"] == "Bearer ocr-secret"


def test_ocr_refusal_and_missing_backend_are_honest(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, Any] = {"text": "请上传清晰的图片，无法识别内容"}
    with _server(_OcrStub, state) as base_url:
        _env_for(monkeypatch, base_url + "/ocr", kind="ocr")
        with pytest.raises(AppError) as refused:
            kb.ingest_document(
                conn, kb.create_kb(conn, "拒答库"), "scan.pdf",
                content_base64=base64.b64encode(_scanned_pdf()).decode("ascii"),
            )
        assert refused.value.normalized_code() == "KB_PREREQUISITES_FAILED"
        assert refused.value.details["reason"] == "ocr_refused"
        assert conn.execute("SELECT count(*) FROM knowledge_docs").fetchone()[0] == 0

    monkeypatch.setenv("POLY_OCR_BACKEND", "none")
    with pytest.raises(AppError) as unavailable:
        extract.parse_document(
            "scan.pdf",
            content_base64=base64.b64encode(_scanned_pdf()).decode("ascii"),
        )
    assert unavailable.value.details["reason"] == "ocr_required"
    assert ocr.ocr_refusal("无法识别图片") is not None
    assert ocr.ocr_refusal("每天凌晨两点执行备份") is None


def test_optional_rerank_reorders_and_falls_back_to_lexical(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    kb_id = kb.create_kb(conn, "重排库")
    kb.ingest_markdown(
        conn, kb_id, "a.md",
        "# 手册\n## 备份\n备份策略每天全量备份，保留最近七份。\n",
    )
    kb.ingest_markdown(
        conn, kb_id, "b.md",
        "# 手册\n## 归档\n归档策略保留备份快照，异地保存。\n",
    )
    baseline = kb.search(conn, kb_id, "备份 保留", top_k=2, rerank=False)
    assert baseline["status"] == "ok"
    assert len(baseline["hits"]) == 2
    baseline_ids = [hit["doc"] for hit in baseline["hits"]]

    state: dict[str, Any] = {}
    with _server(_RerankStub, state) as base_url:
        _env_for(monkeypatch, base_url + "/rerank", kind="rerank")
        monkeypatch.setenv("POLY_RERANK_MODEL", "bge-reranker")
        reranked = kb.search(conn, kb_id, "备份 保留", top_k=2)
        assert reranked["status"] == "ok"
        assert reranked["rerank"]["applied"] is True
        assert reranked["rerank"]["model"] == "bge-reranker"
        assert reranked["reranked"] is True
        assert [hit["doc"] for hit in reranked["hits"]] == list(reversed(baseline_ids))
        assert all("rerankScore" in hit for hit in reranked["hits"])
        assert state["payload"]["query"] == "备份 保留"
        assert state["payload"]["top_n"] == 2
        caps = kb.retrieval_capabilities(conn)
        assert caps["rerank"]["configured"] is True

        calls_before = state["calls"]
        state["status"] = 500
        fallback = kb.search(conn, kb_id, "备份 保留", top_k=2)
        assert fallback["status"] == "ok"
        assert fallback["rerank"]["applied"] is False
        assert fallback["rerank"]["fallback"] == "lexical"
        assert fallback["fallback"].startswith("rerank_http_500")
        assert [hit["doc"] for hit in fallback["hits"]] == baseline_ids
        assert state["calls"] > calls_before

        # Explicit opt-out skips the remote call entirely.
        before_opt_out = state["calls"]
        disabled = kb.search(conn, kb_id, "备份 保留", top_k=2, rerank=False)
        assert "rerank" not in disabled
        assert state["calls"] == before_opt_out

    # Unconfigured rerank is a no-op even when explicitly requested.
    monkeypatch.delenv("POLY_RERANK_URL", raising=False)
    assert rerank.rerank_status()["available"] is False
    assert rerank.is_configured() is False


def test_golden_kb_metrics_and_ci_baseline() -> None:
    result = knowledge_golden.evaluate()
    assert result["count"] >= 50
    assert result["recallAt5"] >= 0.8
    assert result["mrr"] >= 0.6
    baseline = harness.load_baseline()["suites"]
    assert baseline["rag_golden_recall_at_5"] >= 0.8
    assert baseline["rag_golden_mrr"] >= 0.6


def test_memory_probe_suite_reports_hit_conflict_stale_pollution(
    conn: sqlite3.Connection,
) -> None:
    assert 20 <= len(probe_catalog.PROBES) <= 50
    for probe in probe_catalog.PROBES:
        memory_api.create_atom(
            conn, "default", kind="preference", text=probe["memory"],
            confidence=0.95, agent_id="*", owner_id="", by="test",
        )
    metrics = memory_service.quality_metrics(conn, "default", agent_id="*")
    assert metrics["probe"]["total"] == len(probe_catalog.PROBES)
    assert metrics["probe"]["hitRate"] >= 0.85
    assert metrics["probeVersion"] == probe_catalog.PROBE_VERSION
    assert metrics["conflictRate"] == 0.0
    assert metrics["staleRate"] == 0.0
    assert metrics["pollutionRate"] == 0.0
    evaluated = harness._memory_probes_eval()
    assert evaluated["probe"]["hitRate"] == 1.0
    assert evaluated["conflictRate"] == 0.0
    assert evaluated["staleRate"] == 0.0
    assert evaluated["pollutionRate"] == 0.0


def test_memory_query_embedding_cache_avoids_repeat_calls(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    query = "说话方式"
    target = memory_api.create_atom(
        conn, "default", kind="preference", text="回复请先给结论，不要铺垫",
        confidence=0.9, agent_id="*", owner_id="", by="test",
    )
    memory_api.create_atom(
        conn, "default", kind="fact", text="发布窗口是周四",
        confidence=0.9, agent_id="*", owner_id="", by="test",
    )

    class FakeService:
        name = "fake"
        service_id = "ms_fake"
        model = "fake-embed"

    service = FakeService()
    info = {"mode": "hybrid", "label": "混合召回"}
    monkeypatch.setattr(
        memory_service, "_memory_retrieval_state",
        lambda _conn, _tenant: (service, "hybrid", info),
    )
    calls: list[list[str]] = []

    def fake_embed(
        _conn: sqlite3.Connection, _tenant: str, texts: list[str],
    ) -> tuple[list[list[float]], FakeService]:
        calls.append(list(texts))
        vectors = [
            [1.0, 0.0] if ("说话方式" in text or "结论" in text) else [0.0, 1.0]
            for text in texts
        ]
        return vectors, service

    monkeypatch.setattr(runtime, "embed_texts", fake_embed)
    memory_service.clear_query_embedding_cache()

    first = memory_service.recall(
        conn, "default", "agent:default", query, owner_id=None,
    )
    assert first[0]["atomId"] == target["id"]
    assert first[0]["retrievalMode"] == "hybrid"
    first_calls = len(calls)
    assert any(query in batch for batch in calls)

    second = memory_service.recall(
        conn, "default", "agent:default", query, owner_id=None,
    )
    assert second[0]["atomId"] == target["id"]
    assert len(calls) == first_calls
    assert memory_service.query_embedding_cache_info()["size"] >= 1

    memory_service.clear_query_embedding_cache()
    memory_service.recall(conn, "default", "agent:default", query, owner_id=None)
    assert len(calls) == first_calls + 1


def test_memory_recall_char_token_time_budgets(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for index in range(12):
        memory_api.create_atom(
            conn, "default", kind="fact",
            text=f"记住：部署区域说明编号{index}，" + "这是较长的部署区域描述内容" * 8,
            confidence=0.9, agent_id="*", owner_id="", by="test",
        )
    by_chars = memory_service.recall(
        conn, "default", "agent:default", "部署区域",
        max_chars=260, time_budget_ms=2000,
    )
    assert by_chars
    assert sum(len(item["text"]) for item in by_chars) <= 260

    by_tokens = memory_service.recall(
        conn, "default", "agent:default", "部署区域",
        max_tokens=80, time_budget_ms=2000,
    )
    assert by_tokens
    assert sum(memory_service._estimate_tokens(item["text"]) for item in by_tokens) <= 80

    original_rank = memory_service._rank_atoms

    def slow_rank(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        time.sleep(0.02)
        return original_rank(*args, **kwargs)

    monkeypatch.setattr(memory_service, "_rank_atoms", slow_rank)
    tight_time = memory_service.recall(
        conn, "default", "agent:default", "部署区域", time_budget_ms=1,
    )
    assert len(tight_time) <= 1


def test_memory_large_candidate_store_uses_bounded_prefilter(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = int(time.time())
    rows: list[tuple[Any, ...]] = []
    for index in range(650):
        text = (
            f"记住：部署区域匹配目标编号{index}"
            if index % 50 == 0
            else f"记住：日常记录填充内容编号{index}"
        )
        rows.append((
            f"ma_bulk_{index}", "default", "agent:default", "", "user",
            "fact", text, 0.9, "active", now, "explicit_user", "{}",
            now - index, now - index,
        ))
    conn.executemany(
        "INSERT INTO memory_atoms"
        " (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,"
        "  confidence, status, valid_from, source, evidence_json,"
        "  created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()

    scanned: list[int] = []
    original = memory_service._bm25_scores

    def counting_bm25(
        query: str, candidates: list[sqlite3.Row],
    ) -> dict[str, float]:
        scanned.append(len(candidates))
        return original(query, candidates)

    monkeypatch.setattr(memory_service, "_bm25_scores", counting_bm25)
    started = time.perf_counter()
    result = memory_service.recall(
        conn, "default", "agent:default", "部署区域在哪里",
    )
    elapsed = time.perf_counter() - started
    assert result
    assert any("部署区域匹配目标" in item["text"] for item in result)
    assert scanned and max(scanned) <= memory_service.MEMORY_CANDIDATE_LIMIT
    assert elapsed < 2.0
    caps = memory_service.retrieval_capabilities(conn)
    assert caps["budgets"]["candidateThreshold"] == (
        memory_service.MEMORY_CANDIDATE_THRESHOLD
    )


def test_memory_extraction_batch_limits_prompt() -> None:
    raw = [
        {
            "role": "user",
            "text": f"batch-item-{index}: 记住我喜欢简洁回答" + ("x" * 600),
            "thread_id": "th_batch",
        }
        for index in range(80)
    ]
    batch = extractor.batch_items(raw)
    assert 0 < len(batch) <= extractor.MAX_BATCH_ITEMS == 20
    assert sum(len(str(item["text"])) for item in batch) <= extractor.MAX_RAW_CHARS
    assert len(batch) == 16
    prompt = extractor._prompt(raw)
    assert len(prompt) <= extractor.MAX_INPUT == 10_000
    assert "batch-item-0" in prompt
    assert "batch-item-25" not in prompt
    assert extractor.MAX_OUTPUT_TOKENS == 2048
