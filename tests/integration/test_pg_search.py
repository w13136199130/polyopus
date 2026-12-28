"""Real PostgreSQL retrieval checks: tsvector lexical, vector fallback/pgvector, memory."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains import knowledge as kb
from polyopus.domains import memory as mem
from polyopus.domains.knowledge import vector_index
from polyopus.eval.knowledge_golden import GOLDEN, GOLDEN_DOC
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PG_DSN = os.environ.get("POLY_TEST_PG_DSN", "").strip()

pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="POLY_TEST_PG_DSN not configured",
)


@pytest.fixture(scope="module")
def pg_conn() -> Iterator[object]:
    conn = open_connection(PG_DSN)
    try:
        m.apply(conn, m.discover(MIGRATIONS, dialect="postgresql"))
        try:
            # Best effort: exercise pgvector when the server/image provides it;
            # otherwise vector_index falls back to pg-exact.
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            conn.commit()
        except Exception:  # noqa: BLE001 - optional extension
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        yield conn
    finally:
        conn.close()


def _tenant() -> str:
    return "pgsearch_" + secrets.token_hex(4)


def test_pg_lexical_search_and_abstain(pg_conn: object) -> None:
    conn = pg_conn
    tenant = _tenant()
    kb_id = kb.create_kb(conn, "PG 运维库 " + tenant, tenant_id=tenant)
    kb.ingest_markdown(
        conn, kb_id, "ops.md",
        "# 运维手册\n"
        "## 备份策略\n"
        "每天凌晨两点执行全量备份，保留最近七天，备份校验使用 sha256。\n"
        "## 升级流程\n"
        "升级前必须执行 poly migrate，失败时回滚使用备份。\n",
        tenant_id=tenant,
    )

    result = kb.search(conn, kb_id, "备份 保留 多少 天", tenant_id=tenant)
    assert result["status"] == "ok"
    assert result["hits"][0]["doc"] == "ops.md"
    assert "七天" in result["hits"][0]["content"]
    assert "备份策略" in (result["hits"][0]["heading"] or "")

    abstain = kb.search(conn, kb_id, "量子物理 波函数", tenant_id=tenant)
    assert abstain["status"] == "abstain"
    assert abstain["hits"] == []


def test_pg_golden_recall_floor(pg_conn: object) -> None:
    conn = pg_conn
    tenant = _tenant()
    kb_id = kb.create_kb(conn, "PG 黄金库 " + tenant, tenant_id=tenant)
    kb.ingest_markdown(conn, kb_id, "manual.md", GOLDEN_DOC, tenant_id=tenant)
    hits = 0
    reciprocal = 0.0
    misses: list[tuple[str, str]] = []
    for query, expected in GOLDEN:
        result = kb.search(conn, kb_id, query, tenant_id=tenant, top_k=5)
        top5 = result.get("hits") or []
        rank = next(
            (index for index, hit in enumerate(top5, start=1)
             if expected in str(hit["content"])),
            None,
        )
        if rank is None:
            misses.append((query, expected))
        else:
            hits += 1
            reciprocal += 1.0 / rank
    recall = hits / len(GOLDEN)
    mrr = reciprocal / len(GOLDEN)
    assert recall >= 0.8, f"PG recall@5 {recall:.2f} < 0.80; misses={misses}"
    assert mrr >= 0.6, f"PG MRR {mrr:.2f} < 0.60"


def test_pg_vector_index_rebuild_and_search(pg_conn: object) -> None:
    conn = pg_conn
    tenant = _tenant()
    kb_id = kb.create_kb(conn, "PG 向量库 " + tenant, tenant_id=tenant)
    kb.ingest_markdown(
        conn, kb_id, "vec.md",
        "# 向量\n## 备份\n每天备份并保留七份。\n## 升级\n升级前运行 migrate。\n",
        tenant_id=tenant,
    )
    rows = conn.execute(
        "SELECT id, content FROM knowledge_chunks WHERE kb_id = ? ORDER BY id",
        (kb_id,),
    ).fetchall()
    assert rows
    vectors: list[tuple[int, list[float]]] = []
    for row in rows:
        vector = [1.0, 0.0, 0.0] if "备份" in str(row["content"]) else [0.0, 1.0, 0.0]
        vectors.append((int(row["id"]), vector))
        conn.execute(
            "UPDATE knowledge_chunks SET embedding_json = ? WHERE id = ?",
            (json.dumps(vector), int(row["id"])),
        )
    conn.commit()
    assert vector_index.available(conn)

    count = vector_index.rebuild(conn, kb_id, dimension=3, vectors=vectors)
    assert count == len(vectors)
    hits = vector_index.search(
        conn, kb_id, tenant, [1.0, 0.0, 0.0], top_k=3,
    )
    assert hits
    assert "备份" in str(hits[0]["content"])
    assert float(hits[0]["distance"]) < 0.01


def test_pg_memory_recall_uses_database(pg_conn: object) -> None:
    conn = pg_conn
    tenant = _tenant()
    agent = "agent:pg"
    now = 1_700_000_000
    conn.execute(
        "INSERT INTO memory_atoms"
        " (atom_id, tenant_id, agent_id, kind, text, confidence, status,"
        "  source, evidence_json, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "ma_" + secrets.token_hex(6), tenant, agent, "fact",
            "记住：生产备份策略是每天全量并保留七份。", 0.9, "active",
            "explicit_user", "{}", now, now,
        ),
    )
    conn.execute(
        "INSERT INTO memory_atoms"
        " (atom_id, tenant_id, agent_id, kind, text, confidence, status,"
        "  source, evidence_json, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "ma_" + secrets.token_hex(6), tenant, agent, "fact",
            "记住：发布窗口是每周三上午。", 0.9, "active",
            "explicit_user", "{}", now, now,
        ),
    )
    conn.commit()
    recalled = mem.recall(conn, tenant, agent, "备份策略 保留七份")
    assert recalled
    assert "备份" in str(recalled[0]["text"])
