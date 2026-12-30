"""Knowledge SQLite path: chunking, retrieval, gates, golden set (W11 batch 2)."""

# covers: T-KB-03 T-KB-07 T-KB-10

from __future__ import annotations

import base64
import io
import json
import sqlite3
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains import knowledge as kb
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "kb.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


# ---- chunking ----------------------------------------------------------------


def test_chunking_carries_heading_paths_and_budget() -> None:
    section = "部署说明。" * 360  # ~1800 chars, above the 1280-char window
    markdown = f"# 运维手册\n## 部署\n{section}\n## 备份\n每晚自动备份。\n"
    chunks = kb.chunk_markdown(markdown)
    headings = {c.heading_path for c in chunks}
    assert any("运维手册 / 部署" == h for h in headings)
    assert any("运维手册 / 备份" == h for h in headings)
    biggest = max(len(c.content) for c in chunks)
    limit = int(800 * 1.6) + int(800 * 1.6) * 0.15  # budget + overlap slack
    assert biggest <= limit
    long_chunks = [c for c in chunks if "部署说明" in c.content]
    assert len(long_chunks) >= 2  # oversized section split into windows
    assert "部署说明" in long_chunks[1].content[:40] or "部署说明" in (
        long_chunks[1].content[: int(len(long_chunks[1].content) * 0.2)]
    )  # overlap keeps continuity


def test_estimate_tokens_cjk_aware() -> None:
    zh = "中文文本" * 10  # 40 CJK chars -> 40/1.6 = 25
    assert kb.estimate_tokens(zh) == 25
    latin = "word " * 10  # 50 chars -> ~16
    assert 10 <= kb.estimate_tokens(latin) <= 20


# ---- lifecycle gates -----------------------------------------------------------


def test_kb_not_ready_without_documents(conn: sqlite3.Connection) -> None:
    kb_id = kb.create_kb(conn, "空库")
    with pytest.raises(AppError) as exc:
        kb.search(conn, kb_id, "任何问题")
    assert exc.value.normalized_code() == "KB_NOT_READY"


def test_duplicate_document_rejected(conn: sqlite3.Connection) -> None:
    kb_id = kb.create_kb(conn, "配置库")
    body = "# 指南\n## 安装\n运行 make install 完成安装。\n"
    kb.ingest_markdown(conn, kb_id, "guide.md", body)
    with pytest.raises(AppError) as exc:
        kb.ingest_markdown(conn, kb_id, "guide-copy.md", body)
    assert exc.value.normalized_code() == "CONFLICT"
    docs = conn.execute(
        "SELECT count(*) FROM knowledge_docs WHERE kb_id = ?", (kb_id,)
    ).fetchone()[0]
    assert docs == 1


def test_resume_pending_jobs(conn: sqlite3.Connection) -> None:
    kb_id = kb.create_kb(conn, "恢复库")
    kb.ingest_markdown(conn, kb_id, "a.md", "# A\n## 甲\n内容甲。\n")
    conn.execute("UPDATE knowledge_docs SET status = 'processing'")
    conn.commit()
    assert kb.resume_pending_jobs(conn) == 1
    status = conn.execute("SELECT status FROM knowledge_docs").fetchone()[0]
    assert status == "ready"


# ---- retrieval ------------------------------------------------------------------


def test_search_returns_citations_with_span(conn: sqlite3.Connection) -> None:
    kb_id = kb.create_kb(conn, "运维库")
    markdown = (
        "# 运维手册\n"
        "## 备份策略\n"
        "每天凌晨两点执行全量备份，保留最近七天，备份校验和使用 sha256。\n"
        "## 升级流程\n"
        "升级前必须执行 poly migrate，失败时回滚使用备份。\n"
    )
    kb.ingest_markdown(conn, kb_id, "ops.md", markdown)

    result = kb.search(conn, kb_id, "备份 保留 多少 天")
    assert result["status"] == "ok"
    top = result["hits"][0]
    assert top["doc"] == "ops.md"
    assert "备份策略" in (top["heading"] or "")
    assert top["span"][0] <= top["span"][1]
    assert "七天" in top["content"]


def test_search_abstains_on_nothing_relevant(conn: sqlite3.Connection) -> None:
    kb_id = kb.create_kb(conn, "窄库")
    kb.ingest_markdown(conn, kb_id, "only.md", "# 主题\n## 范围\n只谈备案流程细节。\n")
    result = kb.search(conn, kb_id, "量子物理 波函数")
    assert result["status"] == "abstain"
    assert result["hits"] == []


# ---- golden set (W11 exit: recall@5 >= 0.8) --------------------------------------


GOLDEN_DOC = """# PolyOpus 运维手册

## 备份策略
每天凌晨两点执行全量备份，保留最近七份。备份包含 manifest 与 sha256 校验和，
恢复前必须先校验并检查 schema 版本。每季度进行一次恢复演练并留档。

## 升级流程
升级前先执行 poly migrate --check 查看待应用迁移，确认无 SCHEMA_TOO_NEW 错误。
迁移失败时用备份恢复，禁止手工改库。升级后运行 poly doctor 确认六项检查全绿。

## 权限模型
资源默认 private，无授权不可见。授权走 resource_group_grants，effect 支持
allow 与 deny，expires_at 到期自动失效。跨租户共享 v1 不开放。

## 审批与注意力
attention 只能由结构化字段创建，禁止从报告自由文本推断。审批默认三十分钟过期，
过期自动拒绝并记录 expired。人的消息唤醒优先于后台任务。

## 多实例
实例每十五秒上报心跳，超过六十秒判离线。配置、权限、策略与 ACL 的变更递增
config_versions 并让各实例缓存失效。定时任务由租约保证单飞。

## 用量与预算
每个工单可配置 max_total_tokens 预算，超限后执行器报告 blocked 并进入收件箱。
模型用量按 tokens 与 cost_micros 双口径记账，价格表带版本。
"""

GOLDEN: list[tuple[str, str]] = [
    ("备份保留多少份", "七份"),
    ("恢复前要做什么检查", "校验"),
    ("多久演练一次恢复", "季度"),
    ("升级前先跑什么命令", "migrate"),
    ("迁移失败怎么办", "备份恢复"),
    ("升级后用什么确认健康", "doctor"),
    ("资源默认可见性是什么", "private"),
    ("授权过期后怎样", "失效"),
    ("审批默认多久过期", "三十分钟"),
    ("实例多久没心跳算离线", "六十秒"),
    ("定时任务怎么保证不重复", "租约"),
    ("工单预算超限会怎样", "blocked"),
]


def test_golden_set_recall_at_5(conn: sqlite3.Connection) -> None:
    kb_id = kb.create_kb(conn, "黄金集库")
    kb.ingest_markdown(conn, kb_id, "manual.md", GOLDEN_DOC)

    hits = 0
    reciprocal = 0.0
    misses: list[str] = []
    for query, expected in GOLDEN:
        result = kb.search(conn, kb_id, query, top_k=5)
        top5 = result.get("hits", [])
        rank = next(
            (index for index, hit in enumerate(top5, start=1)
             if expected in hit["content"]),
            None,
        )
        if rank is not None:
            hits += 1
            reciprocal += 1.0 / rank
        else:
            misses.append(f"{query} -> expected {expected}")
    recall = hits / len(GOLDEN)
    mrr = reciprocal / len(GOLDEN)
    assert recall >= 0.8, f"recall@5 {recall:.2f} < 0.80; misses: {misses}"
    assert mrr >= 0.6, f"MRR {mrr:.2f} < 0.60; misses: {misses}"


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


def _text_pdf(text: str) -> bytes:
    hex_text = ("feff" + text.encode("utf-16-be").hex()).upper()
    stream = (
        f"BT /F1 12 Tf 72 720 Td <{hex_text}> Tj ET".encode("ascii")
    )
    return _minimal_pdf(stream)


def _minimal_docx(paragraphs: list[tuple[str, str]]) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
        f"<w:r><w:t>{text}</w:t></w:r></w:p>"
        for style, text in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def test_knowledge_api_pdf_and_docx_extraction(tmp_path: Path) -> None:
    db = tmp_path / "kb-files.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        }).status_code == 200
        kb_id = client.post("/api/v1/knowledge-bases", json={
            "name": "文件解析库",
        }).json()["kbId"]

        pdf = _text_pdf("备份策略：每天凌晨执行全量备份，保留最近七份。")
        uploaded_pdf = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/docs",
            json={
                "filename": "manual.pdf",
                "contentBase64": base64.b64encode(pdf).decode("ascii"),
            },
        )
        assert uploaded_pdf.status_code == 201, uploaded_pdf.text
        assert uploaded_pdf.json()["mime"] == "application/pdf"
        pdf_preview = client.get(
            f"/api/v1/knowledge-docs/{uploaded_pdf.json()['docId']}/preview"
        )
        assert pdf_preview.status_code == 200, pdf_preview.text
        assert any(
            "备份策略" in str(chunk["content"])
            for chunk in pdf_preview.json()["chunks"]
        )

        docx = _minimal_docx([
            ("Heading1", "运维手册"),
            ("Normal", "升级前执行 poly migrate 检查迁移。"),
        ])
        uploaded_docx = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/docs",
            json={
                "filename": "runbook.docx",
                "contentBase64": base64.b64encode(docx).decode("ascii"),
            },
        )
        assert uploaded_docx.status_code == 201, uploaded_docx.text
        assert uploaded_docx.json()["mime"].endswith("wordprocessingml.document")
        docx_preview = client.get(
            f"/api/v1/knowledge-docs/{uploaded_docx.json()['docId']}/preview"
        )
        assert any(
            "poly migrate" in str(chunk["content"])
            for chunk in docx_preview.json()["chunks"]
        )
        assert any(
            "运维手册" in str(chunk["heading"])
            for chunk in docx_preview.json()["chunks"]
        )

        scanned = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/docs",
            json={
                "filename": "scan.pdf",
                "contentBase64": base64.b64encode(
                    _minimal_pdf(b"BT /F1 12 Tf 72 720 Td ET")
                ).decode("ascii"),
            },
        )
        assert scanned.status_code == 503, scanned.text
        assert scanned.json()["error"]["code"] == "KB_PREREQUISITES_FAILED"
        assert scanned.json()["error"]["details"]["reason"] == "ocr_required"

        unsupported = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/docs",
            json={"filename": "data.json", "content": "{}"},
        )
        assert unsupported.status_code == 415, unsupported.text
        assert unsupported.json()["error"]["code"] == "KB_UNSUPPORTED_TYPE"


def test_knowledge_api_crud_upload_preview_search(tmp_path: Path) -> None:
    db = tmp_path / "kb-api.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        }).status_code == 200
        created = client.post("/api/v1/knowledge-bases", json={
            "name": "运维库", "description": "api test",
        })
        assert created.status_code == 201, created.text
        kb_id = created.json()["kbId"]
        assert client.get("/api/v1/knowledge-bases").json()["items"][0]["kbId"] == kb_id

        upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
            "filename": "ops.md",
            "content": "# 运维\n## 备份\n每天备份，保留七份。\n",
        })
        assert upload.status_code == 201, upload.text
        doc_id = upload.json()["docId"]
        docs = client.get(f"/api/v1/knowledge-bases/{kb_id}/docs").json()["items"]
        assert docs[0]["docId"] == doc_id

        preview = client.get(f"/api/v1/knowledge-docs/{doc_id}/preview")
        assert preview.status_code == 200, preview.text
        assert any(
            "备份" in str(chunk["heading"])
            for chunk in preview.json()["chunks"]
        )

        listing = client.get("/api/v1/knowledge-bases").json()
        assert listing["retrieval"]["embeddingConfigured"] is False
        assert listing["retrieval"]["modes"] == ["lexical"]

        search = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份",
        })
        assert search.status_code == 200, search.text
        assert search.json()["status"] == "ok"
        assert search.json()["hits"][0]["doc"] == "ops.md"

        dense = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份", "mode": "dense",
        })
        assert dense.status_code == 503
        assert dense.json()["error"]["code"] == "KB_PREREQUISITES_FAILED"
        assert dense.json()["error"]["details"]["reason"] == "embedding_not_configured"

        hybrid = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份", "mode": "hybrid",
        })
        assert hybrid.status_code == 200, hybrid.text
        assert hybrid.json()["mode"] == "lexical"
        assert hybrid.json()["fallback"] == "embedding_not_configured"

        assert client.delete(f"/api/v1/knowledge-docs/{doc_id}").status_code == 200
        assert client.get(f"/api/v1/knowledge-bases/{kb_id}/docs").json()["items"] == []
        assert client.delete(f"/api/v1/knowledge-bases/{kb_id}").status_code == 200
        assert client.get("/api/v1/knowledge-bases").json()["items"] == []


# ---- D-04: real semantic retrieval, vector index, job queue ------------------


def _semantic_vector(text: str, dimension: int = 3) -> list[float]:
    vector = [0.0] * max(1, dimension)
    if any(token in text for token in ("备份", "保留", "数据保护", "备份策略")):
        vector[0] = 1.0
    elif any(token in text for token in ("升级", "迁移", "migrate")):
        vector[min(1, len(vector) - 1)] = 1.0
    elif any(token in text for token in ("权限", "可见", "授权")):
        vector[min(2, len(vector) - 1)] = 1.0
    else:
        vector[-1] = 1.0
    return vector


class _EmbeddingStub(BaseHTTPRequestHandler):
    state: dict[str, Any] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        self.state["calls"] = int(self.state.get("calls", 0)) + 1
        if not self.path.endswith("/embeddings"):
            self.send_response(404)
            self.end_headers()
            return
        if self.state.get("fail"):
            body = b"embedding provider unavailable"
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
            inputs = payload.get("input") or []
        except (ValueError, UnicodeDecodeError):
            inputs = []
        dimension = int(self.state.get("dimension", 3))
        data = [
            {
                "index": index,
                "embedding": _semantic_vector(str(text), dimension),
            }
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
    handler = type("Handler", (_EmbeddingStub,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _knowledge_client(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db = tmp_path / "kb-semantic.db"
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
        yield client, db


def _configure_remote_embedding(client: TestClient, base_url: str) -> None:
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


def test_dense_and_hybrid_semantic_hits_use_sqlite_vec(tmp_path: Path) -> None:
    state: dict[str, Any] = {"fail": False, "dimension": 3}
    with _embedding_server(state) as base_url, _knowledge_client(tmp_path) as (client, db):
        _configure_remote_embedding(client, base_url)
        kb_id = client.post("/api/v1/knowledge-bases", json={
            "name": "语义库",
        }).json()["kbId"]
        upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
            "filename": "semantic.md",
            "content": (
                "# 运维\n## 备份策略\n每天全量备份，保留最近七份。\n"
                "## 升级流程\n升级前执行 poly migrate --check。\n"
            ),
        })
        assert upload.status_code == 201, upload.text

        capabilities = client.get("/api/v1/knowledge-bases").json()["retrieval"]
        assert capabilities["featureEnabled"] is True
        assert capabilities["prerequisitesOk"] is True
        assert capabilities["embeddingSemantic"] is True
        assert capabilities["vectorBackend"]["engine"] == "sqlite-vec"
        assert capabilities["vectorBackend"]["available"] is True
        assert {"lexical", "dense", "hybrid"} <= set(capabilities["modes"])
        assert all(check["ok"] for check in capabilities["checks"])

        kb_row = next(
            item for item in client.get("/api/v1/knowledge-bases").json()["items"]
            if item["kbId"] == kb_id
        )
        assert kb_row["embeddingDim"] == 3
        assert kb_row["embeddingModel"] == "BAAI/bge-m3"

        # Purely semantic query: no lexical bigram overlap with the backup chunk.
        lexical = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "数据保护", "mode": "lexical",
        })
        assert lexical.status_code == 200, lexical.text
        assert lexical.json()["status"] == "abstain"

        dense = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "数据保护", "mode": "dense",
        })
        assert dense.status_code == 200, dense.text
        dense_body = dense.json()
        assert dense_body["status"] == "ok"
        assert dense_body["mode"] == "embedding"
        assert dense_body["vectorBackend"] == "sqlite-vec"
        assert dense_body["embedding"]["semantic"] is True
        assert dense_body["embedding"]["dimension"] == 3
        assert dense_body["hits"][0]["doc"] == "semantic.md"
        assert "七份" in dense_body["hits"][0]["content"]

        hybrid = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "数据保护", "mode": "hybrid",
        })
        assert hybrid.status_code == 200, hybrid.text
        hybrid_body = hybrid.json()
        assert hybrid_body["status"] == "ok"
        assert hybrid_body["mode"] == "hybrid"
        assert hybrid_body["components"]["embedding"] >= 1
        assert hybrid_body["vectorBackend"] == "sqlite-vec"
        assert hybrid_body["hits"][0]["doc"] == "semantic.md"

        conn = sqlite3.connect(str(db))
        try:
            table = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name LIKE 'kb_vec_%' ORDER BY name",
            ).fetchone()
            assert table is not None and str(table[0]).startswith("kb_vec_")
            jobs = conn.execute(
                "SELECT status, kind FROM knowledge_embedding_jobs",
            ).fetchall()
            assert ("done", "embed") in jobs
        finally:
            conn.close()


def test_knowledge_query_embedding_cache_avoids_repeat_calls(tmp_path: Path) -> None:
    from polyopus.domains.knowledge import retrieval

    state: dict[str, Any] = {"fail": False, "dimension": 3}
    with _embedding_server(state) as base_url, _knowledge_client(tmp_path) as (client, _db):
        _configure_remote_embedding(client, base_url)
        kb_id = client.post("/api/v1/knowledge-bases", json={
            "name": "缓存库",
        }).json()["kbId"]
        upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
            "filename": "cache.md",
            "content": "# 运维\n## 备份\n每天全量备份，保留最近七份。\n",
        })
        assert upload.status_code == 201, upload.text
        retrieval.clear_query_embedding_cache()
        before = int(state.get("calls", 0))
        first = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "数据保护", "mode": "dense",
        })
        assert first.status_code == 200, first.text
        after_first = int(state.get("calls", 0))
        assert after_first > before
        second = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "数据保护", "mode": "dense",
        })
        assert second.status_code == 200, second.text
        assert int(state.get("calls", 0)) == after_first
        assert retrieval.query_embedding_cache_info()["size"] >= 1
        retrieval.clear_query_embedding_cache()
        third = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "数据保护", "mode": "dense",
        })
        assert third.status_code == 200, third.text
        assert int(state.get("calls", 0)) == after_first + 1


def test_embedding_dimension_mismatch_is_recorded_and_rejected(tmp_path: Path) -> None:
    state: dict[str, Any] = {"fail": False, "dimension": 3}
    with _embedding_server(state) as base_url, _knowledge_client(tmp_path) as (client, _db):
        _configure_remote_embedding(client, base_url)
        kb_id = client.post("/api/v1/knowledge-bases", json={
            "name": "维度库",
        }).json()["kbId"]
        upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
            "filename": "dim.md",
            "content": "# 备份\n每天备份，保留七份。\n",
        })
        assert upload.status_code == 201, upload.text
        doc_id = upload.json()["docId"]

        state["dimension"] = 2
        dense = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份", "mode": "dense",
        })
        assert dense.status_code == 503, dense.text
        error = dense.json()["error"]
        assert error["code"] == "KB_PREREQUISITES_FAILED"
        assert error["details"]["reason"] == "embedding_dimension_mismatch"
        assert error["details"]["expected"] == 3
        assert error["details"]["actual"] == 2

        reindex_doc = client.post(f"/api/v1/knowledge-docs/{doc_id}/reindex")
        assert reindex_doc.status_code == 200, reindex_doc.text
        jobs = client.get(
            f"/api/v1/knowledge-bases/{kb_id}/embedding-jobs",
        ).json()
        doc_job = next(
            job for job in jobs["items"]
            if job["docId"] == doc_id and job["kind"] == "embed"
        )
        assert doc_job["status"] == "dead"
        assert doc_job["attempts"] == 3
        assert doc_job["errorCode"] == "KB_PREREQUISITES_FAILED"
        assert "embedding_dimension_mismatch" in str(doc_job["error"])
        assert jobs["stats"]["dead"] >= 1

        # Full rebuild is the explicit dimension migration path.
        reindex_all = client.post(f"/api/v1/knowledge-bases/{kb_id}/reindex-all")
        assert reindex_all.status_code == 200, reindex_all.text
        assert reindex_all.json()["embeddingDim"] == 2
        dense_ok = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份", "mode": "dense",
        })
        assert dense_ok.status_code == 200, dense_ok.text
        assert dense_ok.json()["embedding"]["dimension"] == 2


def test_embedding_failure_dead_letters_and_retry_recovers(tmp_path: Path) -> None:
    state: dict[str, Any] = {"fail": True, "dimension": 3}
    with _embedding_server(state) as base_url, _knowledge_client(tmp_path) as (client, _db):
        _configure_remote_embedding(client, base_url)
        kb_id = client.post("/api/v1/knowledge-bases", json={
            "name": "失败恢复库",
        }).json()["kbId"]
        upload = client.post(f"/api/v1/knowledge-bases/{kb_id}/docs", json={
            "filename": "recover.md",
            "content": "# 备份\n每天备份，保留七份。\n",
        })
        assert upload.status_code == 201, upload.text

        # Lexical search remains available while embedding is in the DLQ.
        lexical = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份", "mode": "lexical",
        })
        assert lexical.status_code == 200, lexical.text
        assert lexical.json()["status"] == "ok"

        listing = client.get(
            f"/api/v1/knowledge-bases/{kb_id}/embedding-jobs",
        ).json()
        job = next(item for item in listing["items"] if item["kind"] == "embed")
        assert job["status"] == "dead"
        assert job["attempts"] == 3
        assert job["errorCode"] == "MODEL_NOT_AVAILABLE"
        assert listing["stats"]["dead"] == 1

        state["fail"] = False
        retried = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/embedding-jobs/{job['jobId']}/retry",
        )
        assert retried.status_code == 200, retried.text
        assert retried.json()["status"] == "done"
        assert retried.json()["attempts"] == 1
        dense = client.post(f"/api/v1/knowledge-bases/{kb_id}/search", json={
            "query": "备份保留几份", "mode": "dense",
        })
        assert dense.status_code == 200, dense.text
        assert dense.json()["status"] == "ok"


def test_embedding_queue_single_runner_and_resume(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from polyopus.domains.knowledge import embedding, jobs
    from polyopus.platform.jobs import JobRuntime
    from polyopus.workers import jobs_loop

    kb_id = kb.create_kb(conn, "队列库")
    first_id = jobs.enqueue(
        conn, tenant_id="default", kb_id=kb_id, doc_id="kd_1", kind="embed",
    )
    second_id = jobs.enqueue(
        conn, tenant_id="default", kb_id=kb_id, doc_id="kd_2", kind="embed",
    )
    assert embedding.adopt_pending_job_rows(conn) == 2
    runtime = jobs_loop.register_builtin_handlers(
        JobRuntime(conn, owner="embed-worker"),
    )
    first = runtime.claim(queue="knowledge.embed")
    assert first is not None and first.payload["jobId"] == first_id
    # Concurrency cap: a second runner cannot claim while one is running.
    assert runtime.claim(queue="knowledge.embed") is None
    assert runtime.complete(
        first.job_id, owner=runtime.owner,
        lease_token=first.lease_token or "", result={"jobId": first_id},
    ) is True
    # Startup recovery moves an interrupted mirror row back to pending and
    # re-adopts it into the unified queue.
    conn.execute(
        "UPDATE knowledge_embedding_jobs SET status = 'running'"
        " WHERE job_id = ?", (second_id,),
    )
    conn.commit()
    assert embedding.resume_pending_jobs(conn) >= 1
    row = conn.execute(
        "SELECT status FROM knowledge_embedding_jobs WHERE job_id = ?",
        (second_id,),
    ).fetchone()
    assert row["status"] == "pending"
    monkeypatch.setattr(
        embedding, "_process_embedding_job", lambda _conn, _job: None,
    )
    stats = embedding.process_pending_jobs(conn)
    assert stats["done"] == 2
    mirror = jobs.queue_stats(conn, "default", kb_id=kb_id)
    assert mirror["done"] == 2 and mirror["pending"] == 0
    assert mirror["running"] == 0


def test_retrieval_capabilities_report_gate_checks(conn: sqlite3.Connection) -> None:
    caps = kb.retrieval_capabilities(conn)
    assert caps["featureEnabled"] is False
    assert caps["prerequisitesOk"] is False
    assert caps["embeddingConfigured"] is False
    assert caps["modes"] == ["lexical"]
    checks = {item["id"]: item for item in caps["checks"]}
    assert checks["feature_enabled"]["ok"] is False
    assert checks["embedding_service"]["ok"] is False
    assert checks["vector_backend"]["ok"] is True
    assert caps["vectorBackend"]["engine"] == "sqlite-vec"


def test_search_debug_metadata_and_golden_eval_api(tmp_path: Path) -> None:
    with _knowledge_client(tmp_path) as (client, _db):
        created = client.post("/api/v1/knowledge-bases", json={"name": "评测库"})
        assert created.status_code == 201, created.text
        kb_id = created.json()["kbId"]
        uploaded = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/docs",
            json={"filename": "manual.md", "content": GOLDEN_DOC},
        )
        assert uploaded.status_code == 201, uploaded.text

        searched = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/search",
            json={"query": "备份保留多少份", "mode": "lexical"},
        )
        assert searched.status_code == 200, searched.text
        search_body = searched.json()
        assert search_body["status"] == "ok"
        assert search_body["latencyMs"] >= 1
        assert search_body["candidateCount"] > 0
        assert search_body["aclFiltered"] == 0
        top = search_body["hits"][0]
        assert top["chunkId"] and top["docId"]
        assert isinstance(top["score"], (int, float))

        evaluated = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/eval",
            json={
                "cases": [
                    {"query": query, "expected": expected}
                    for query, expected in GOLDEN
                ],
                "topK": 5,
                "mode": "lexical",
            },
        )
        assert evaluated.status_code == 200, evaluated.text
        body = evaluated.json()
        assert body["kbId"] == kb_id
        assert body["total"] == len(GOLDEN)
        assert body["k"] == 5
        assert body["recallAtK"] >= 0.8
        assert body["mrr"] >= 0.6
        assert 0.0 <= body["faithfulness"] <= 1.0
        assert body["passed"] is True
        assert body["latencyMs"] >= 1
        assert body["thresholds"] == {"recallAtK": 0.8, "mrr": 0.6}
        assert len(body["cases"]) == len(GOLDEN)
        first = body["cases"][0]
        assert first["recall"] is True
        assert isinstance(first["rank"], int) and first["rank"] >= 1
        assert first["durationMs"] >= 1
        assert first["hits"]

        empty = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/eval",
            json={"cases": []},
        )
        assert empty.status_code == 422

        bad_case = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/eval",
            json={"cases": [{"query": "问题", "expected": ""}]},
        )
        assert bad_case.status_code == 422

        client.cookies.clear()
        unauth = client.post(
            f"/api/v1/knowledge-bases/{kb_id}/eval",
            json={"cases": [{"query": "问题", "expected": "答案"}]},
        )
        assert unauth.status_code == 401
