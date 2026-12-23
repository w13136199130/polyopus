"""N-07: bounded knowledge document parsing concurrency and RESOURCE failures."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from polyopus.config import Settings
from polyopus.domains.knowledge import extract
from polyopus.domains.knowledge import service as kb
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_parse_concurrency_is_bounded_to_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = threading.Lock()
    active = 0
    peak = 0

    def fake_impl(filename: str, **kwargs: object) -> extract.ExtractedDocument:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return extract.ExtractedDocument(
            text="parsed", mime="text/plain", size=6, sha256="0" * 64,
        )

    monkeypatch.setattr(extract, "_parse_document_impl", fake_impl)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(
            lambda _index: extract.parse_document("a.txt", content="hello"),
            range(4),
        ))
    assert [item.text for item in results] == ["parsed"] * 4
    assert peak == 2


def test_document_memory_limit_records_failed_resource(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "n07.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        kb_id = kb.create_kb(conn, "资源限制库")
        settings = Settings(knowledge_doc_max_memory_bytes=32)
        with pytest.raises(AppError) as exc:
            kb.ingest_document(
                conn, kb_id, "big.txt", content="x" * 200, settings=settings,
            )
        assert exc.value.code == "KB_DOC_PARSE_FAILED"
        assert exc.value.details["reason"] == "resource_limit"
        assert exc.value.details["errorCode"] == "RESOURCE"
        docs = kb.list_docs(conn, kb_id)
        assert len(docs) == 1
        assert docs[0]["status"] == "failed"
        assert docs[0]["errorCode"] == "RESOURCE"
        assert docs[0]["chunkCount"] == 0
        assert kb.get_kb(conn, kb_id)["docCount"] == 0
        chunks = conn.execute(
            "SELECT count(*) FROM knowledge_chunks WHERE kb_id = ?", (kb_id,),
        ).fetchone()[0]
        assert int(chunks) == 0
    finally:
        conn.close()
