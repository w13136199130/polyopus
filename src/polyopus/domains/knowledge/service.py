"""Knowledge: ingest -> structure-aware chunks -> FTS5 retrieval (W11 batch 2).

docs/03 §7 SQLite path: chunk by heading hierarchy (400-800 tokens CJK-aware,
10-15% overlap), BM25 via a runtime FTS5 index (a derived index, not schema
truth, so it never enters docs/31), citations carry doc/heading/char span,
low confidence abstains instead of inventing, and a KB without ready docs
fails KB_NOT_READY instead of searching an empty index.
"""

from __future__ import annotations

from typing import Any

from .catalog import (
    _doc,
    _doc_view,
    _ingest_text,
    _kb,
    _kb_view,
    create_kb,
    delete_doc,
    delete_kb,
    doc_kb_id,
    ensure_access,
    get_doc,
    get_kb,
    ingest_document,
    ingest_markdown,
    list_docs,
    list_kbs,
    preview_doc,
    reindex_all,
    reindex_doc,
    update_kb,
)

# ruff: noqa: F401 - compatibility facade re-exports all split knowledge APIs
from .chunking import (
    ABSTAIN_BM25,
    CHARS_PER_TOKEN,
    FTS_PREFIX,
    OVERLAP_RATIO,
    TARGET_MAX_TOKENS,
    TARGET_MIN_TOKENS,
    TENANT,
    TOP_K,
    Chunk,
    _bigram_tokens,
    _match_expression,
    _reindex_lexical,
    _split_sections,
    chunk_markdown,
    ensure_index,
    estimate_tokens,
    fts_table,
)
from .embedding import (
    _apply_embedding_metadata,
    _embed_and_store_rows,
    _embedding_available,
    _embedding_service,
    _embedding_version,
    _parse_vector,
    _process_embedding_job,
    _reindex_kb,
    _schedule_embedding_job,
    _sync_vector_index,
    list_embedding_jobs,
    process_pending_jobs,
    resume_pending_jobs,
    retry_embedding_job,
)
from .embedding import (
    handle_embedding_job as _handle_embedding_job,
)
from .retrieval import (
    _apply_rerank,
    _fuse_rrf,
    _lexical_search,
    _vector_info,
    _vector_search,
    retrieval_capabilities,
    search,
)


def handle_embedding_job(ctx: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Registerable JobRuntime handler bound to this module's processor attr.

    Keeping the lookup on the service module preserves test/plugin monkeypatch
    hooks on ``knowledge_service._process_embedding_job``.
    """
    return _handle_embedding_job(
        ctx, payload, processor=_process_embedding_job,
    )


__all__ = [
    "_doc",
    "_doc_view",
    "_ingest_text",
    "_kb",
    "_kb_view",
    "create_kb",
    "delete_doc",
    "delete_kb",
    "doc_kb_id",
    "ensure_access",
    "get_doc",
    "get_kb",
    "ingest_document",
    "ingest_markdown",
    "list_docs",
    "list_kbs",
    "preview_doc",
    "reindex_all",
    "reindex_doc",
    "update_kb",
    "ABSTAIN_BM25",
    "CHARS_PER_TOKEN",
    "FTS_PREFIX",
    "OVERLAP_RATIO",
    "TARGET_MAX_TOKENS",
    "TARGET_MIN_TOKENS",
    "TENANT",
    "TOP_K",
    "Chunk",
    "_bigram_tokens",
    "_match_expression",
    "_reindex_lexical",
    "_split_sections",
    "chunk_markdown",
    "ensure_index",
    "estimate_tokens",
    "fts_table",
    "_apply_embedding_metadata",
    "_embed_and_store_rows",
    "_embedding_available",
    "_embedding_service",
    "_embedding_version",
    "_parse_vector",
    "_process_embedding_job",
    "_reindex_kb",
    "_schedule_embedding_job",
    "_sync_vector_index",
    "list_embedding_jobs",
    "handle_embedding_job",
    "process_pending_jobs",
    "resume_pending_jobs",
    "retry_embedding_job",
    "_apply_rerank",
    "_fuse_rrf",
    "_lexical_search",
    "_vector_info",
    "_vector_search",
    "retrieval_capabilities",
    "search",
]
