"""Chat attachments: multipart/JSON upload + ACL-checked download (LV2-04)."""

from __future__ import annotations

import base64
import binascii
import json
import os
import tempfile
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


async def _read_json_upload(
    request: Request, max_bytes: int,
) -> tuple[bytes, str, str | None, str | None, str | None, bool, str]:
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
        return (
            data, name, mime, thread_id, None,
            bool(body.get("autoExtract") or body.get("auto_extract")),
            str(body.get("mode") or "act").strip().lower() or "act",
        )
    raise AppError(
        "UNSUPPORTED_MEDIA_TYPE",
        details={"contentType": content_type[:120]},
    )


_MIRROR_SUFFIXES = frozenset({".pdf", ".docx", ".doc", ".md", ".markdown", ".txt"})


def _mirror_to_workspace(
    conn: Connection,
    *,
    request: Request,
    user: User,
    filename: str,
    source_path: Path,
    thread_id: str | None,
    scope_hint: str = "",
) -> str:
    from polyopus.domains.agents import workspace as agent_workspace
    from polyopus.domains.storage import scope as storage_scope

    suffix = Path(filename).suffix.lower()
    if suffix not in _MIRROR_SUFFIXES:
        return ""
    settings = request.app.state.settings
    base = Path(settings.workspace_dir).expanduser().resolve()
    try:
        clean_scope = str(scope_hint or "").strip()
        if clean_scope.startswith("agent:"):
            agent_id = clean_scope.split(":", 1)[1].strip()
            scope = storage_scope.resolve_agent_scope(
                conn, settings=settings, tenant_id=user.tenant_id,
                user_id=user.user_id, agent_id=agent_id,
            )
        elif clean_scope == "user" or not thread_id:
            scope = storage_scope.resolve_user_scope(
                conn, settings=settings, tenant_id=user.tenant_id,
                user_id=user.user_id,
            )
        else:
            scope = storage_scope.scope_for_thread(
                conn, settings=settings, tenant_id=user.tenant_id,
                thread_id=thread_id, base=base,
            )
        scope.ensure_ready()
        directory = scope.path / "uploads"
        directory.mkdir(parents=True, exist_ok=True)
        meta = agent_workspace.save_upload_file(
            scope.path, name=filename, source_path=source_path,
            directory=directory,
            max_bytes=max(1, int(settings.max_upload_mb)) * 1024 * 1024,
        )
        rel = str(meta["path"])
        scope.sync_up(rel)
        storage_scope.record_scope_change(
            conn, tenant_id=user.tenant_id, scope=scope, rel=rel,
            source="chat.attachment",
        )
        conn.commit()
        return rel
    except Exception:  # noqa: BLE001 - mirroring must not fail chat upload
        return ""


def _attach_report_if_detected(
    conn: Connection,
    *,
    request: Request,
    user: User,
    uploaded: dict[str, Any],
    filename: str,
    mime: str,
    source_path: Path,
    thread_id: str | None,
    auto_extract: bool = False,
    mode: str = "act",
) -> dict[str, Any]:
    from polyopus.domains.reports import detect
    from polyopus.domains.reports import service as report_service

    if not detect.is_flood_report(filename, mime, source_path=source_path):
        return uploaded
    from polyopus.domains.identity import rbac

    if not rbac.has_permission(user, "knowledge:write"):
        uploaded["reportError"] = "report_permission_required"
        return uploaded
    settings = request.app.state.settings
    try:
        report = report_service.upload_report(
            conn,
            tenant_id=user.tenant_id,
            user_id=user.user_id,
            filename=filename,
            mime=mime,
            source_path=source_path,
            data_dir=Path(settings.data_dir),
            settings=settings,
            attachment_id=str(uploaded.get("attachmentId") or uploaded.get("id") or ""),
            thread_id=thread_id or "",
        )
        uploaded["reportId"] = report["reportId"]
        uploaded["reportStatus"] = "detected"
        # Detection alone never starts a billable model call. The caller must
        # opt in explicitly, and even then only an Act turn with the report
        # tool enabled by the expert's pinned capability snapshot may enqueue.
        if not auto_extract:
            return uploaded
        if mode != "act":
            uploaded["reportStatus"] = "needs_act_mode"
            return uploaded
        if not thread_id:
            uploaded["reportStatus"] = "needs_thread"
            return uploaded
        thread_row = conn.execute(
            "SELECT agent_id, agent_version_id FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (user.tenant_id, thread_id),
        ).fetchone()
        if thread_row is None or not thread_row["agent_id"]:
            uploaded["reportStatus"] = "needs_expert_capability"
            return uploaded
        agent_id = str(thread_row["agent_id"])
        version_id = (
            str(thread_row["agent_version_id"])
            if thread_row["agent_version_id"] else None
        )
        from polyopus.domains.capabilities.snapshot import load_snapshot
        from polyopus.domains.tools import service as tools_service

        snapshot = load_snapshot(
            conn, tenant_id=user.tenant_id, thread_id=thread_id,
            enabled=bool(getattr(settings, "capability_snapshot_read", True)),
            version_id=version_id,
        )
        if snapshot.tools is None or "report.extract" not in snapshot.tools:
            uploaded["reportStatus"] = "blocked_by_capability"
            return uploaded
        if not tools_service.tool_enablement(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
        ).enabled("report.extract"):
            uploaded["reportStatus"] = "blocked_by_tool_switch"
            return uploaded
        run = report_service.create_extraction(
            conn,
            tenant_id=user.tenant_id,
            report_id=str(report["reportId"]),
            user_id=user.user_id,
        )
        uploaded["reportRunId"] = run["runId"]
        uploaded["reportStatus"] = run.get("status") or "queued"
        uploaded["reportTemplateId"] = run.get("templateId") or ""
        uploaded["reportModel"] = run.get("model") or ""
        uploaded["reportProvider"] = run.get("provider") or ""
    except Exception as exc:  # noqa: BLE001 - attachment upload still succeeds
        uploaded["reportError"] = str(getattr(exc, "message", exc))[:200]
    return uploaded


@router.post("")
async def upload_attachment(
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    max_bytes = _upload_limit(request)
    settings = request.app.state.settings
    content_type = request.headers.get("content-type", "")
    if content_type.lower().startswith("multipart/form-data"):
        from polyopus.api.upload_stream import read_multipart_upload

        incoming = await read_multipart_upload(
            request,
            max_bytes=max_bytes,
            temp_dir=_data_dir(request) / "tmp",
            too_large_code="ATTACHMENT_TOO_LARGE",
        )
        try:
            thread_id = _thread_of(
                request,
                incoming.fields.get("threadId")
                or incoming.fields.get("thread_id"),
            )
            override_name = (
                incoming.fields.get("name")
                or incoming.fields.get("filename")
                or ""
            ).strip()
            if thread_id:
                conversations.ensure_access(
                    conn, tenant_id=user.tenant_id, thread_id=thread_id,
                    user_id=user.user_id, write=True,
                )
            filename = override_name or incoming.filename
            auto_extract = str(
                incoming.fields.get("autoExtract")
                or incoming.fields.get("auto_extract") or ""
            ).strip().lower() in ("1", "true", "yes", "on")
            upload_mode = str(
                incoming.fields.get("mode") or "act"
            ).strip().lower() or "act"
            uploaded = attachments_svc.create_attachment(
                conn,
                tenant_id=user.tenant_id,
                source_path=incoming.path,
                filename=filename,
                mime=incoming.content_type,
                thread_id=thread_id,
                data_dir=_data_dir(request),
                max_bytes=max_bytes,
                actor_id=user.user_id,
                settings=settings,
            )
            workspace_path = _mirror_to_workspace(
                conn, request=request, user=user, filename=filename,
                source_path=incoming.path, thread_id=thread_id,
                scope_hint=str(incoming.fields.get("scope") or ""),
            )
            if workspace_path:
                uploaded["workspacePath"] = workspace_path
            uploaded = _attach_report_if_detected(
                conn, request=request, user=user, uploaded=uploaded,
                filename=filename, mime=incoming.content_type or "",
                source_path=incoming.path, thread_id=thread_id,
                auto_extract=auto_extract, mode=upload_mode,
            )
            return uploaded
        finally:
            incoming.cleanup()
    (
        data, filename, mime, thread_id, _, auto_extract, upload_mode,
    ) = await _read_json_upload(
        request, max_bytes,
    )
    if thread_id:
        conversations.ensure_access(
            conn, tenant_id=user.tenant_id, thread_id=thread_id,
            user_id=user.user_id, write=True,
        )
    uploaded = attachments_svc.create_attachment(
        conn,
        tenant_id=user.tenant_id,
        data=data,
        filename=filename,
        mime=mime,
        thread_id=thread_id,
        data_dir=_data_dir(request),
        max_bytes=max_bytes,
        actor_id=user.user_id,
        settings=settings,
    )
    temp_dir = _data_dir(request) / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    handle, raw_name = tempfile.mkstemp(prefix="chat-upload-", dir=temp_dir)
    temp_path = Path(raw_name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        workspace_path = _mirror_to_workspace(
            conn, request=request, user=user, filename=filename,
            source_path=temp_path, thread_id=thread_id,
        )
        if workspace_path:
            uploaded["workspacePath"] = workspace_path
        uploaded = _attach_report_if_detected(
            conn, request=request, user=user, uploaded=uploaded,
            filename=filename, mime=mime or "", source_path=temp_path,
            thread_id=thread_id,
            auto_extract=auto_extract, mode=upload_mode,
        )
    finally:
        temp_path.unlink(missing_ok=True)
    return uploaded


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
