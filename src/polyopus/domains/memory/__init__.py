"""Memory domain (three logical tiers over memory_events + memory_atoms)."""

from polyopus.domains.memory.scope import (
    MemoryAccess,
    memory_access,
    memory_enabled_for,
    thread_memory_scopes,
)
from polyopus.domains.memory.service import (
    capture_raw,
    clear_query_embedding_cache,
    expire_candidates,
    extract_candidates,
    hybrid_rank,
    load_raw,
    mark_raw_processed,
    owner_of_thread,
    pending_raw,
    promote,
    quality_metrics,
    query_embedding_cache_info,
    recall,
    retrieval_capabilities,
    screen_sensitive,
    stage_candidates,
)

__all__ = [
    "capture_raw",
    "clear_query_embedding_cache",
    "query_embedding_cache_info",
    "expire_candidates",
    "extract_candidates",
    "load_raw",
    "mark_raw_processed",
    "owner_of_thread",
    "pending_raw",
    "hybrid_rank",
    "promote",
    "quality_metrics",
    "recall",
    "retrieval_capabilities",
    "screen_sensitive",
    "stage_candidates",
    "MemoryAccess",
    "memory_access",
    "memory_enabled_for",
    "thread_memory_scopes",
]
