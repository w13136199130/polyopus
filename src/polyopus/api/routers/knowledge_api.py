"""Knowledge base/document API (V1-13, docs/29 §knowledge)."""

from __future__ import annotations

import time
from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.knowledge import eval as knowledge_eval
from polyopus.domains.knowledge import service

router = APIRouter(tags=["knowledge"])


class KbCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    visibility: str | None = Field(
        default=None, pattern="^(private|team|tenant|public)$",
    )


class KbPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    visibility: str | None = Field(
        default=None, pattern="^(private|team|tenant|public)$",
    )


class DocCreateBody(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content: str | None = None
    content_base64: str | None = Field(
        default=None, max_length=16_000_000,
        validation_alias=AliasChoices("contentBase64", "content_base64"),
    )


class SearchBody(BaseModel):
    query: str = Field(min_length=1)
    topK: int = Field(default=8, ge=1, le=50)
    mode: Literal["auto", "lexical", "dense", "hybrid"] = "auto"
    rerank: bool | None = None


class KnowledgeEvalCaseRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    expected: str = Field(min_length=1, max_length=1000)


class KnowledgeEvalRequest(BaseModel):
    cases: list[KnowledgeEvalCaseRequest] = Field(min_length=1, max_length=100)
    topK: int = Field(default=5, ge=1, le=50)
    mode: Literal["auto", "lexical", "dense", "hybrid"] = "lexical"


@router.get("/knowledge-bases")
def list_kbs(
    request: Request,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.list_kbs(
            conn, tenant_id=user.tenant_id, viewer_id=user.user_id,
        ),
        "retrieval": service.retrieval_capabilities(
            conn, tenant_id=user.tenant_id,
            settings=getattr(request.app.state, "settings", None),
        ),
    }


@router.post("/knowledge-bases", status_code=201)
def create_kb(
    body: KbCreateBody,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    kb_id = service.create_kb(
        conn, body.name, tenant_id=user.tenant_id,
        description=body.description,
        created_by=user.user_id,
        visibility=body.visibility or "private",
    )
    return service.get_kb(conn, kb_id, tenant_id=user.tenant_id)


@router.patch("/knowledge-bases/{kb_id}")
def update_kb(
    kb_id: str,
    body: KbPatchBody,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    return service.update_kb(
        conn, kb_id, tenant_id=user.tenant_id, name=body.name,
        description=body.description, visibility=body.visibility,
    )


@router.delete("/knowledge-bases/{kb_id}")
def delete_kb(
    kb_id: str,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    service.delete_kb(conn, kb_id, tenant_id=user.tenant_id)
    return {"ok": True, "kbId": kb_id}


@router.get("/knowledge-bases/{kb_id}/docs")
def list_docs(
    kb_id: str,
    q: str | None = Query(default=None),
    folder: str | None = Query(default=None),
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id,
    )
    return {
        "items": service.list_docs(
            conn, kb_id, tenant_id=user.tenant_id, q=q, folder=folder
        )
    }


@router.post("/knowledge-bases/{kb_id}/docs", status_code=201)
def upload_doc(
    kb_id: str,
    body: DocCreateBody,
    request: Request,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    doc_id = service.ingest_document(
        conn, kb_id, body.filename, content=body.content,
        content_base64=body.content_base64, tenant_id=user.tenant_id,
        settings=getattr(request.app.state, "settings", None),
    )
    return service.get_doc(conn, doc_id, tenant_id=user.tenant_id)


@router.post("/knowledge-bases/{kb_id}/reindex-all")
def reindex_all(
    kb_id: str,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    return service.reindex_all(
        conn, kb_id, tenant_id=user.tenant_id
    )


@router.get("/knowledge-bases/{kb_id}/embedding-jobs")
def list_embedding_jobs(
    kb_id: str,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id,
    )
    return service.list_embedding_jobs(conn, user.tenant_id, kb_id)


@router.post("/knowledge-bases/{kb_id}/embedding-jobs/{job_id}/retry")
def retry_embedding_job(
    kb_id: str,
    job_id: str,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    return service.retry_embedding_job(
        conn, user.tenant_id, kb_id, job_id,
    )


@router.post("/knowledge-bases/{kb_id}/search")
def search(
    kb_id: str,
    body: SearchBody,
    request: Request,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id,
    )
    started = time.perf_counter()
    result = service.search(
        conn, kb_id, body.query, tenant_id=user.tenant_id, top_k=body.topK,
        mode=body.mode, rerank=body.rerank,
        settings=getattr(request.app.state, "settings", None),
    )
    kb_view = service.get_kb(conn, kb_id, tenant_id=user.tenant_id)
    result["latencyMs"] = max(1, round((time.perf_counter() - started) * 1000))
    result["candidateCount"] = int(kb_view.get("chunkCount") or 0)
    # v1 access is enforced at the KB boundary (visibility/owner/grants)
    # before retrieval, so there is no per-chunk ACL filter count yet.
    result["aclFiltered"] = 0
    return result


@router.post("/knowledge-bases/{kb_id}/eval")
def eval_kb(
    kb_id: str,
    body: KnowledgeEvalRequest,
    request: Request,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Run a golden set against this KB and report recall@k/MRR/faithfulness."""
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id,
    )
    return knowledge_eval.evaluate_kb(
        conn, kb_id, tenant_id=user.tenant_id,
        cases=[item.model_dump() for item in body.cases],
        top_k=body.topK, mode=body.mode,
        settings=getattr(request.app.state, "settings", None),
    )


@router.get("/knowledge-docs/{doc_id}")
def get_doc(
    doc_id: str,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    from polyopus.domains.documents import access as document_access

    if not document_access.ensure_view_read(
        conn, tenant_id=user.tenant_id, user_id=user.user_id,
        kind="knowledge", view_id=doc_id,
    ):
        kb_id = service.doc_kb_id(conn, doc_id, tenant_id=user.tenant_id)
        service.ensure_access(
            conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id,
        )
    return service.get_doc(conn, doc_id, tenant_id=user.tenant_id)


@router.get("/knowledge-docs/{doc_id}/preview")
def preview_doc(
    doc_id: str,
    chunk_id: str | None = Query(default=None, alias="chunkId", max_length=200),
    limit: int = Query(default=5, ge=1, le=50),
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Chunk preview of a document; ``chunkId`` anchors it at one chunk (the
    target of a chat citation jump)."""
    from polyopus.domains.documents import access as document_access

    if not document_access.ensure_view_read(
        conn, tenant_id=user.tenant_id, user_id=user.user_id,
        kind="knowledge", view_id=doc_id,
    ):
        kb_id = service.doc_kb_id(conn, doc_id, tenant_id=user.tenant_id)
        service.ensure_access(
            conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id,
        )
    return service.preview_doc(
        conn, doc_id, tenant_id=user.tenant_id, limit=limit, chunk_id=chunk_id,
    )


@router.post("/knowledge-docs/{doc_id}/reindex")
def reindex_doc(
    doc_id: str,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    kb_id = service.doc_kb_id(conn, doc_id, tenant_id=user.tenant_id)
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    return service.reindex_doc(conn, doc_id, tenant_id=user.tenant_id)


@router.delete("/knowledge-docs/{doc_id}")
def delete_doc(
    doc_id: str,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    kb_id = service.doc_kb_id(conn, doc_id, tenant_id=user.tenant_id)
    service.ensure_access(
        conn, kb_id, tenant_id=user.tenant_id, user_id=user.user_id, write=True,
    )
    service.delete_doc(conn, doc_id, tenant_id=user.tenant_id)
    return {"ok": True, "docId": doc_id}
