"""Flood-impact report library and extraction API."""

from __future__ import annotations

from pathlib import Path
from sqlite3 import Connection
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.api.upload_stream import read_multipart_upload
from polyopus.domains.identity.service import User
from polyopus.domains.reports import service
from polyopus.domains.reports import template as report_template

router = APIRouter(prefix="/reports", tags=["reports"])


class ExtractionCreateBody(BaseModel):
    template_id: str = Field(
        default=report_template.TEMPLATE_ID,
        validation_alias=AliasChoices("templateId", "template_id"),
    )
    model: str = Field(
        default="",
        validation_alias=AliasChoices("model", "modelHint", "model_hint"),
    )
    force: bool = Field(default=False)
    retry_of: str | None = Field(
        default=None, validation_alias=AliasChoices("retryOf", "retry_of"),
    )


class ReportReviewBody(BaseModel):
    field_key: str = Field(
        min_length=1, max_length=1000,
        validation_alias=AliasChoices("fieldKey", "field_key"),
    )
    action: Literal["accept", "not_applicable", "correct", "resolve_conflict"]
    value: str | None = Field(default=None, max_length=4000)
    note: str = Field(default="", max_length=4000)


def _settings(request: Request) -> Any:
    return request.app.state.settings


@router.get("/templates")
def list_templates(
    user: User = Depends(require_permission("knowledge:read")),
) -> dict[str, object]:
    del user
    return {"items": report_template.list_templates()}


@router.get("/documents")
def list_documents(
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, object]:
    return {
        "items": service.list_reports(
            conn, tenant_id=user.tenant_id, user_id=user.user_id, limit=limit,
        ),
    }


@router.post("/documents", status_code=201)
async def upload_document(
    request: Request,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = _settings(request)
    max_bytes = max(1, int(settings.max_upload_mb)) * 1024 * 1024
    incoming = await read_multipart_upload(
        request,
        max_bytes=max_bytes,
        temp_dir=Path(settings.data_dir) / "tmp",
        too_large_code="PAYLOAD_TOO_LARGE",
    )
    try:
        filename = str(
            incoming.fields.get("filename")
            or incoming.fields.get("name")
            or incoming.filename
        ).strip()
        return service.upload_report(
            conn,
            tenant_id=user.tenant_id,
            user_id=user.user_id,
            filename=filename,
            mime=incoming.content_type or "",
            source_path=incoming.path,
            data_dir=Path(settings.data_dir),
            settings=settings,
        )
    finally:
        incoming.cleanup()


@router.get("/documents/{report_id}")
def get_document(
    report_id: str,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.get_report(
        conn,
        tenant_id=user.tenant_id,
        report_id=report_id,
        user_id=user.user_id,
    )


@router.get("/documents/{report_id}/source")
def download_document(
    report_id: str,
    request: Request,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> FileResponse:
    from polyopus.domains.documents import access as document_access

    document_access.ensure_view_read(
        conn, tenant_id=user.tenant_id, user_id=user.user_id,
        kind="report", view_id=report_id,
    )
    settings = _settings(request)
    target, filename, mime = service.source_path(
        conn,
        tenant_id=user.tenant_id,
        report_id=report_id,
        data_dir=Path(settings.data_dir),
        settings=settings,
        user_id=user.user_id,
    )
    return FileResponse(target, media_type=mime, filename=filename)


@router.post("/documents/{report_id}/extractions", status_code=202)
def start_extraction(
    report_id: str,
    body: ExtractionCreateBody,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.create_extraction(
        conn,
        tenant_id=user.tenant_id,
        report_id=report_id,
        user_id=user.user_id,
        template_id=body.template_id,
        model_hint=body.model,
        force=body.force,
        retry_of=body.retry_of,
    )


@router.get("/extractions")
def list_extractions(
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
    report_id: str | None = Query(default=None, alias="reportId"),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, object]:
    return {
        "items": service.list_extractions(
            conn,
            tenant_id=user.tenant_id,
            report_id=report_id,
            user_id=user.user_id,
            limit=limit,
        ),
    }


@router.get("/extractions/{run_id}")
def get_extraction(
    run_id: str,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.get_extraction(
        conn, tenant_id=user.tenant_id, run_id=run_id, user_id=user.user_id,
    )


@router.get("/extractions/{run_id}/result")
def get_extraction_result(
    run_id: str,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.extraction_result(
        conn, tenant_id=user.tenant_id, run_id=run_id, user_id=user.user_id,
    )


@router.post("/extractions/{run_id}/cancel")
def cancel_extraction(
    run_id: str,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.cancel_extraction(
        conn, tenant_id=user.tenant_id, run_id=run_id, user_id=user.user_id,
    )


@router.get("/extractions/{run_id}/review")
def get_extraction_review(
    run_id: str,
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.review_view(
        conn, tenant_id=user.tenant_id, run_id=run_id,
        user_id=user.user_id,
    )


@router.post("/extractions/{run_id}/review")
def review_extraction(
    run_id: str,
    body: ReportReviewBody,
    request: Request,
    user: User = Depends(require_permission("knowledge:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = _settings(request)
    return service.apply_review(
        conn,
        tenant_id=user.tenant_id,
        run_id=run_id,
        user_id=user.user_id,
        field_key=body.field_key,
        action=body.action,
        value=body.value,
        note=body.note,
        data_dir=Path(settings.data_dir),
        settings=settings,
    )


@router.get("/extractions/{run_id}/download")
def download_extraction(
    run_id: str,
    request: Request,
    format: str = Query(default="md"),
    user: User = Depends(require_permission("knowledge:read")),
    conn: Connection = Depends(get_db),
) -> FileResponse:
    from polyopus.domains.documents import access as document_access

    clean_fmt = str(format or "md").lower()
    if clean_fmt in ("markdown", "md"):
        clean_fmt = "md"
    elif clean_fmt in ("doc", "docx", "word"):
        clean_fmt = "docx"
    document_access.ensure_view_read(
        conn, tenant_id=user.tenant_id, user_id=user.user_id,
        kind="export", view_id=f"{run_id}:{clean_fmt}",
    )
    settings = _settings(request)
    target, filename, mime = service.run_file(
        conn,
        tenant_id=user.tenant_id,
        run_id=run_id,
        fmt=format,
        data_dir=Path(settings.data_dir),
        settings=settings,
        user_id=user.user_id,
    )
    return FileResponse(target, media_type=mime, filename=filename)


__all__ = ["router"]
