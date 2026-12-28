"""Chat attachments: multipart/JSON upload + ACL-checked download (LV2-04)."""

from __future__ import annotations

import base64
import binascii
import json
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.conversations import attachments as attachments_svc
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/attachments", tags=["attachments"])


def _upload_limit(request: Request) -> int:
    settings = request.app.state.settings
    return max(1, int(settings.max_upload_mb)) * 1024 * 1024


def _data_dir(request: Request) -> Path:
    return Path(request.app.state.settings.data_dir)


def _thread_of(
    request: Request, explicit: str | None = None,
) -> str | None:
    value = explicit or request.query_params.get("threadId") or request.query_params.get(
        "thread_id"
    )
    return value.strip() if value and value.strip() else None


def _parse_multipart(
    content_type: str, raw: bytes,
) -> tuple[dict[str, str], tuple[str, str, str, bytes]]:
    message = BytesParser(policy=email_policy).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1")
        + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
    )
    if not message.is_multipart():
        raise AppError(
            "VALIDATION_FAILED", details={"field": "file", "reason": "multipart"},
        )
    fields: dict[str, str] = {}
    files: list[tuple[str, str, str, bytes]] = []
    for part in message.iter_parts():
        disposition = part.get_content_disposition()
        if disposition != "form-data":
            continue
        name = str(part.get_param("name", header="content-disposition") or "")
        filename = part.get_filename()
        raw_part = part.get_payload(decode=True)
        payload = raw_part if isinstance(raw_part, bytes) else b""
        if filename is not None:
            files.append((
                name,
                str(filename),
                str(part.get_content_type() or "application/octet-stream"),
                payload,
            ))
        elif name:
            try:
                fields[name] = payload.decode("utf-8")
            except UnicodeDecodeError:
                fields[name] = ""
    if not files:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "file", "reason": "required"},
        )
    preferred = next(
        (item for item in files if item[0] in ("file", "attachment", "document", "upload")),
        files[0],
    )
    return fields, preferred


async def _read_upload(
    request: Request, max_bytes: int,
) -> tuple[bytes, str, str | None, str | None, str | None]:
    content_type = request.headers.get("content-type", "")
    declared_length = request.headers.get("content-length")
    if declared_length and declared_length.isdigit():
        # base64 JSON is ~4/3 of raw bytes; allow that overhead before rejecting.
        cap = max_bytes * 2 + 64 * 1024
        if int(declared_length) > cap:
            raise AppError(
                "ATTACHMENT_TOO_LARGE",
                details={"limit": max_bytes},
            )
    raw = await request.body()
    lower = content_type.lower()
    if lower.startswith("multipart/form-data"):
        fields, part = _parse_multipart(content_type, raw)
        _, filename, part_mime, data = part
        thread_id = _thread_of(
            request, fields.get("threadId") or fields.get("thread_id"),
        )
        override_name = (fields.get("name") or fields.get("filename") or "").strip()
        return data, override_name or filename, part_mime, thread_id, None
    if lower.startswith("application/json") or not lower:
        try:
            body: Any = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError) as exc:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "body"},
            ) from exc
        if not isinstance(body, dict):
            raise AppError("VALIDATION_FAILED", details={"field": "body"})
        name = str(body.get("name") or body.get("filename") or "").strip()
        if not name:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "name", "reason": "required"},
            )
        raw_mime = body.get("mime") or body.get("contentType") or body.get("content_type")
        mime: str | None = str(raw_mime) if raw_mime else None
        encoded = (
            body.get("contentBase64")
            if body.get("contentBase64") is not None
            else body.get("content_base64")
        )
        if isinstance(encoded, str):
            try:
                data = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise AppError(
                    "VALIDATION_FAILED", details={"field": "contentBase64"},
                ) from exc
        elif isinstance(body.get("content"), str):
            data = str(body["content"]).encode("utf-8")
        else:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "contentBase64", "reason": "required"},
            )
        declared_size = body.get("size")
        if isinstance(declared_size, int) and declared_size > max_bytes:
            raise AppError(
                "ATTACHMENT_TOO_LARGE",
                details={"size": declared_size, "limit": max_bytes},
            )
        thread_id = _thread_of(
            request, str(body.get("threadId") or body.get("thread_id") or "") or None,
        )
        return data, name, mime, thread_id, None
    raise AppError(
        "UNSUPPORTED_MEDIA_TYPE",
        details={"contentType": content_type[:120]},
    )


@router.post("")
async def upload_attachment(
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    max_bytes = _upload_limit(request)
    data, filename, mime, thread_id, _ = await _read_upload(request, max_bytes)
    if thread_id:
        conversations.ensure_access(
            conn, tenant_id=user.tenant_id, thread_id=thread_id,
            user_id=user.user_id, write=True,
        )
    return attachments_svc.create_attachment(
        conn,
        tenant_id=user.tenant_id,
        data=data,
        filename=filename,
        mime=mime,
        thread_id=thread_id,
        data_dir=_data_dir(request),
        max_bytes=max_bytes,
        actor_id=user.user_id,
        settings=request.app.state.settings,
    )


@router.get("/{attachment_id}")
def get_attachment(
    attachment_id: str,
    request: Request,
    meta: bool = Query(default=False),
    inline: bool = Query(default=False),
    display: bool = Query(default=False),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> Any:
    row = attachments_svc.get_row(
        conn, tenant_id=user.tenant_id, attachment_id=attachment_id,
    )
    attachments_svc.ensure_download_access(
        conn, row, tenant_id=user.tenant_id,
        thread_id=str(row["thread_id"] or "") or None,
        viewer_id=user.user_id,
    )
    if meta:
        return attachments_svc.attachment_view(conn, row)
    variant = "display" if display else "original"
    target = attachments_svc.download_path(
        conn, row, data_dir=_data_dir(request), variant=variant,
        settings=request.app.state.settings,
    )
    media_type = str(row["mime"] or "application/octet-stream")
    if display and "display_mime" in row.keys() and row["display_mime"]:
        media_type = str(row["display_mime"])
    return FileResponse(
        target,
        media_type=media_type,
        filename=str(row["filename"] or target.name),
        content_disposition_type="inline" if (inline or display) else "attachment",
    )
