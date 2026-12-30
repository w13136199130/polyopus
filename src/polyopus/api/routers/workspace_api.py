"""Scoped workspace browser for the chat Dock.

Every conversation sees one sandbox root:

    user scope   -> tenants/<tenant>/users/<user>/workspaces/default
    agent scope  -> tenants/<tenant>/users/<user>/workspaces/agents/<agent>

The tree only exposes that root (outputs/notes/uploads + files). Expert config
and published versions live under tenants/<tenant>/agents/<agent>/ and are
edited through the agent drawer, never through the file manager.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
import os
import shutil
import tempfile
from pathlib import Path
from sqlite3 import Connection

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.agents import docs as workspace_docs
from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.audit import service as audit
from polyopus.domains.identity.service import User
from polyopus.domains.storage import scope as storage_scope
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/workspace", tags=["workspace"])

MAX_ENTRIES = 500
MAX_DIRECTORY_SCAN = 2_000
MAX_DEPTH = 4
MAX_PREVIEW_BYTES = 200_000
UPLOADS_DIR = "uploads"
PROTECTED_ROOTS = {"outputs", "notes", "uploads"}


class WorkspaceWriteBody(BaseModel):
    scope: str = "user"
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=1_000_000)


class WorkspaceFolderBody(BaseModel):
    scope: str = "user"
    path: str = Field(min_length=1, max_length=500)


class WorkspaceRenameBody(BaseModel):
    scope: str = "user"
    from_path: str = Field(
        validation_alias=AliasChoices("fromPath", "from_path"),
        min_length=1, max_length=500,
    )
    to_path: str = Field(
        validation_alias=AliasChoices("toPath", "to_path"),
        min_length=1, max_length=500,
    )


class WorkspaceUploadBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(
        validation_alias=AliasChoices("contentBase64", "content_base64"),
    )
    content_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices("contentType", "content_type"),
    )
    target_dir: str = Field(
        default=UPLOADS_DIR,
        validation_alias=AliasChoices("targetDir", "target_dir"),
        max_length=500,
    )
    scope: str = "user"


def _workspace_root(request: Request) -> Path:
    if hasattr(request.app.state, "request_settings"):
        return Path(request.app.state.request_settings.workspace_dir)
    return Path(request.app.state.settings.workspace_dir)


def _scope(
    request: Request, conn: Connection, user: User, scope: str,
) -> storage_scope.WorkspaceScope:
    raw = (scope or "user").strip()
    if raw.startswith("ticket:"):
        ticket_id = raw.split(":", 1)[1].strip()
        from polyopus.domains.tickets import access as ticket_access
        from polyopus.domains.tickets import service as ticket_service

        ticket_access.check_access(
            conn, tenant_id=user.tenant_id, ticket_id=ticket_id,
            user_id=user.user_id, is_admin="*" in user.permissions,
            mode="read",
        )
        thread_id = ticket_service.thread_of_ticket(conn, ticket_id)
        return storage_scope.scope_for_thread(
            conn, settings=request.app.state.settings,
            tenant_id=user.tenant_id, thread_id=thread_id,
            base=_workspace_root(request),
        )
    agent_id: str | None = None
    if raw.startswith("agent:"):
        agent_id = raw.split(":", 1)[1].strip()
        row = conn.execute(
            "SELECT 1 FROM agents WHERE tenant_id = ? AND agent_id = ?"
            " AND deleted_at IS NULL",
            (user.tenant_id, agent_id),
        ).fetchone()
        if row is None:
            raise AppError("NOT_FOUND", details={"agentId": agent_id})
    settings = request.app.state.settings
    if agent_id:
        return storage_scope.resolve_agent_scope(
            conn, settings=settings, tenant_id=user.tenant_id,
            user_id=user.user_id, agent_id=agent_id,
        )
    return storage_scope.resolve_user_scope(
        conn, settings=settings, tenant_id=user.tenant_id, user_id=user.user_id,
    )


def _auto_roots(
    request: Request, user: User, conn: Connection,
) -> list[Path]:
    """Current user's scopes across every configured backend."""
    return storage_scope.auto_roots(
        conn, settings=request.app.state.settings,
        tenant_id=user.tenant_id, user_id=user.user_id,
    )


def _resolve(root: Path, rel: str) -> Path:
    target = (root / rel).resolve() if rel else root
    if target != root and not target.is_relative_to(root):
        raise AppError("FORBIDDEN", details={"reason": "outside_workspace"})
    return target


def _clean_rel(value: str, field: str = "path") -> str:
    """Validate a user-supplied relative path (Unicode names allowed)."""
    raw = value.replace("\\", "/").strip().strip("/")
    parts = raw.split("/")
    if (
        not raw
        or len(raw) > 500
        or any(part in {"", ".", ".."} or part.startswith(".") for part in parts)
        or any("\x00" in part for part in parts)
    ):
        raise AppError("VALIDATION_FAILED", details={"field": field})
    return raw


def _mutation_target(root: Path, rel: str, field: str = "path") -> Path:
    """Resolve a path for create/rename/delete, rejecting symlink escapes."""
    clean = _clean_rel(rel, field)
    candidate = root
    for part in clean.split("/"):
        candidate = candidate / part
        if candidate.is_symlink():
            raise AppError("FORBIDDEN", details={"reason": "symlink"})
    target = candidate.resolve()
    if target != root and not target.is_relative_to(root):
        raise AppError("FORBIDDEN", details={"reason": "outside_workspace"})
    return target


def _audit(
    conn: Connection, user: User, action: str, path: str,
    detail: dict[str, object] | None = None,
) -> None:
    audit.record(
        conn, tenant_id=user.tenant_id, action=action, result="ok",
        actor_id=user.user_id, resource_type="workspace",
        resource_id=path, detail=detail or {},
    )
    conn.commit()


def _entry(root: Path, path: Path) -> dict[str, object]:
    stat = path.stat()
    return {
        "name": path.name,
        "path": path.relative_to(root).as_posix(),
        "type": "dir" if path.is_dir() else "file",
        "size": 0 if path.is_dir() else int(stat.st_size),
        "modified": int(stat.st_mtime),
    }


def _walk(
    root: Path, current: Path, depth: int, budget: list[int],
) -> list[dict[str, object]]:
    if depth > MAX_DEPTH or budget[0] <= 0:
        return []
    children: list[Path] = []
    scanned = 0
    try:
        with os.scandir(current) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                scanned += 1
                if scanned > MAX_DIRECTORY_SCAN:
                    budget[1] = 1
                    break
                children.append(Path(entry.path))
    except OSError:
        return []
    children.sort(key=lambda p: (p.is_file(), p.name.lower()))
    out: list[dict[str, object]] = []
    for child in children:
        if budget[0] <= 0:
            break
        try:
            if child.is_symlink():
                resolved = child.resolve()
                if not resolved.is_relative_to(root):
                    continue
            item = _entry(root, child)
        except OSError:
            continue
        budget[0] -= 1
        if item["type"] == "dir":
            item["children"] = _walk(root, child, depth + 1, budget)
        out.append(item)
    return out


def _children_sorted(
    root: Path, current: Path, *, max_scan: int,
) -> tuple[list[Path], bool]:
    children: list[Path] = []
    scanned = 0
    truncated = False
    try:
        with os.scandir(current) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                scanned += 1
                if scanned > max_scan:
                    truncated = True
                    break
                child = Path(entry.path)
                if child.is_symlink() and not child.resolve().is_relative_to(root):
                    continue
                children.append(child)
    except OSError:
        return [], False
    children.sort(key=lambda path: (path.is_file(), path.name.lower()))
    return children, truncated


def _unique_target(directory: Path, name: str) -> Path:
    target = directory / name
    if not target.exists():
        return target
    stem = target.stem or name
    suffix = target.suffix
    index = 1
    while True:
        candidate = directory / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _link_workspace_document(
    conn: Connection,
    user: User,
    workspace: storage_scope.WorkspaceScope,
    rel: str,
    *,
    filename: str,
    sha256: str,
    size: int,
    mime: str,
    source: str,
) -> str:
    from polyopus.domains.documents import service as document_service

    return document_service.link_workspace_file(
        conn,
        tenant_id=user.tenant_id,
        scope_key=workspace.scope_key,
        rel=rel,
        filename=filename,
        sha256=sha256,
        size=size,
        mime=mime,
        created_by=user.user_id,
        metadata={"source": source},
    )


@router.get("/docs")
def workspace_docs_list(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    raw = (scope or "user").strip()
    agent_id = raw.split(":", 1)[1].strip() if raw.startswith("agent:") else None
    if agent_id:
        row = conn.execute(
            "SELECT 1 FROM agents WHERE tenant_id = ? AND agent_id = ?"
            " AND deleted_at IS NULL",
            (user.tenant_id, agent_id),
        ).fetchone()
        if row is None:
            raise AppError("NOT_FOUND", details={"agentId": agent_id})
    return {"items": workspace_docs.build_docs(
        conn, user=user, workspace_root=_workspace_root(request),
        agent_id=agent_id,
    )}


@router.get("/tree")
def workspace_tree(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    path: str = Query(default="", max_length=500),
    depth: int | None = Query(default=None, ge=1, le=8),
    offset: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1, le=500),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = _scope(request, conn, user, scope)
    workspace.ensure_ready()
    root = workspace.path
    start = _resolve(root, path)
    if not start.is_dir():
        raise AppError("NOT_FOUND", details={"reason": "not_a_directory"})
    pagination: dict[str, object] = {}
    if depth is not None or limit is not None or offset:
        page_limit = int(limit if limit is not None else 200)
        page_depth = int(depth if depth is not None else 1)
        children, scan_truncated = _children_sorted(
            root, start, max_scan=50_000,
        )
        total = len(children)
        page = children[offset:offset + page_limit]
        items: list[dict[str, object]] = []
        for child in page:
            try:
                item = _entry(root, child)
            except OSError:
                continue
            if page_depth > 1 and item["type"] == "dir":
                nested_budget = [max(1, page_limit - len(items)), 0]
                item["children"] = _walk(root, child, 2, nested_budget)
            items.append(item)
        end = offset + len(page)
        has_more = end < total
        pagination = {
            "total": total,
            "offset": offset,
            "limit": page_limit,
            "nextOffset": end if has_more else None,
            "hasMore": has_more,
        }
        truncated = has_more or scan_truncated
    else:
        budget = [MAX_ENTRIES, 0]
        items = _walk(root, start, 1, budget)
        truncated = budget[0] <= 0 or budget[1] == 1
    from polyopus.domains.documents import service as document_service

    paths: list[str] = []

    def walk_paths(entries: list[dict[str, object]]) -> None:
        for item in entries:
            paths.append(f"{workspace.scope_key}/{item['path']}")
            children = item.get("children")
            if isinstance(children, list):
                walk_paths(children)

    walk_paths(items)
    refs = document_service.document_ids_for_views(
        conn, tenant_id=user.tenant_id, kind="workspace", view_ids=paths,
    )

    def annotate(entries: list[dict[str, object]]) -> None:
        for item in entries:
            document_id = refs.get(f"{workspace.scope_key}/{item['path']}")
            if document_id:
                item["documentId"] = document_id
            children = item.get("children")
            if isinstance(children, list):
                annotate(children)

    annotate(items)
    return {
        "root": str(root),
        "storageBackend": workspace.backend_name,
        "remoteRoot": workspace.remote_root,
        "path": start.relative_to(root).as_posix() if start != root else "",
        "items": items,
        "truncated": truncated,
        **pagination,
    }


@router.get("/file")
def workspace_file(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    path: str = Query(min_length=1, max_length=500),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if scope == "auto":
        for candidate in _auto_roots(request, user, conn):
            target = _resolve(candidate, path)
            if target.is_file():
                root = candidate
                break
        else:
            raise AppError("NOT_FOUND", details={"reason": "not_a_file"})
    else:
        workspace = _scope(request, conn, user, scope)
        workspace.ensure_ready()
        root = workspace.path
        target = _resolve(root, path)
    if not target.is_file():
        raise AppError("NOT_FOUND", details={"reason": "not_a_file"})
    if target.stat().st_size > MAX_PREVIEW_BYTES:
        raise AppError(
            "PAYLOAD_TOO_LARGE",
            details={"limit": MAX_PREVIEW_BYTES, "path": path},
        )
    raw = target.read_bytes()
    if b"\x00" in raw:
        raise AppError("UNSUPPORTED", details={"reason": "binary", "path": path})
    return {
        "path": target.relative_to(root).as_posix(),
        "content": raw.decode("utf-8", errors="replace"),
        "size": len(raw),
    }


@router.put("/file")
def write_file(
    body: WorkspaceWriteBody,
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = _scope(request, conn, user, body.scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    # Keep the historical 403 for traversal/outside-workspace paths, then
    # enforce mutation rules (hidden/symlink rejection).
    _resolve(root, body.path)
    target = _mutation_target(root, body.path)
    rel = target.relative_to(root).as_posix()
    if rel in PROTECTED_ROOTS:
        raise AppError("FORBIDDEN", details={"reason": "managed_directory"})
    if target.is_dir():
        raise AppError("VALIDATION_FAILED", details={"path": "is_a_directory"})
    target.parent.mkdir(parents=True, exist_ok=True)
    data = body.content.encode("utf-8")
    if len(data) > 1_000_000:
        raise AppError("PAYLOAD_TOO_LARGE", details={"limit": 1_000_000})
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    workspace.sync_up(rel)
    _link_workspace_document(
        conn, user, workspace, rel,
        filename=Path(rel).name,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        mime=mimetypes.guess_type(rel)[0] or "text/plain",
        source="workspace.write",
    )
    storage_scope.record_scope_change(
        conn, tenant_id=user.tenant_id, scope=workspace, rel=rel,
        source="workspace.write",
    )
    _audit(conn, user, "workspace.write", rel, {"size": len(data)})
    return {
        "path": rel,
        "content": body.content,
        "size": len(data),
    }


@router.get("/download")
def download_file(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    path: str = Query(min_length=1, max_length=500),
    inline: bool = Query(default=False),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> FileResponse:
    if scope == "auto":
        for candidate in _auto_roots(request, user, conn):
            target = _resolve(candidate, path)
            if target.is_file():
                break
        else:
            raise AppError("NOT_FOUND", details={"reason": "not_a_file"})
    else:
        workspace = _scope(request, conn, user, scope)
        workspace.ensure_ready()
        root = workspace.path
        target = _resolve(root, path)
    if not target.is_file():
        raise AppError("NOT_FOUND", details={"reason": "not_a_file"})
    return FileResponse(
        target, media_type=mimetypes.guess_type(target.name)[0],
        filename=target.name,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.post("/uploads", status_code=201)
def upload_file(
    body: WorkspaceUploadBody,
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "contentBase64"},
        ) from exc
    workspace = _scope(request, conn, user, body.scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    raw_dir = body.target_dir.replace("\\", "/").strip().strip("/")
    if raw_dir:
        directory = _mutation_target(root, raw_dir, "targetDir")
        if not directory.is_dir():
            raise AppError(
                "NOT_FOUND", details={"reason": "not_a_directory"},
            )
    else:
        directory = root
    settings = (
        request.app.state.request_settings
        if hasattr(request.app.state, "request_settings")
        else request.app.state.settings
    )
    meta = agent_workspace.save_upload(
        root, name=body.name, data=data, directory=directory,
        max_bytes=max(1, int(settings.max_upload_mb)) * 1024 * 1024,
    )
    rel = str(meta["path"])
    workspace.sync_up(rel)
    _link_workspace_document(
        conn, user, workspace, rel,
        filename=str(meta.get("name") or Path(rel).name),
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        mime=str(
            body.content_type
            or mimetypes.guess_type(body.name)[0]
            or "application/octet-stream"
        ),
        source="workspace.upload",
    )
    storage_scope.record_scope_change(
        conn, tenant_id=user.tenant_id, scope=workspace, rel=rel,
        source="workspace.upload",
    )
    conn.commit()
    meta["contentType"] = (
        body.content_type
        or mimetypes.guess_type(body.name)[0]
        or "application/octet-stream"
    )
    return meta


@router.post("/uploads/multipart", status_code=201)
async def upload_file_multipart(
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Streaming multipart workspace upload for large files."""
    from polyopus.api.upload_stream import read_multipart_upload

    settings = (
        request.app.state.request_settings
        if hasattr(request.app.state, "request_settings")
        else request.app.state.settings
    )
    max_bytes = max(1, int(settings.max_upload_mb)) * 1024 * 1024
    incoming = await read_multipart_upload(
        request,
        max_bytes=max_bytes,
        temp_dir=Path(settings.data_dir) / "tmp",
        too_large_code="PAYLOAD_TOO_LARGE",
    )
    try:
        scope_name = str(incoming.fields.get("scope") or "user").strip() or "user"
        raw_target = incoming.fields.get("targetDir")
        if raw_target is None:
            raw_target = incoming.fields.get("target_dir")
        if raw_target is None:
            raw_target = UPLOADS_DIR
        raw_dir = str(raw_target).replace("\\", "/").strip().strip("/")
        name = str(
            incoming.fields.get("name") or incoming.filename or ""
        ).strip()
        workspace = _scope(request, conn, user, scope_name)
        storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
        workspace.ensure_ready()
        root = workspace.path
        if raw_dir:
            directory = _mutation_target(root, raw_dir, "targetDir")
            if not directory.is_dir():
                raise AppError(
                    "NOT_FOUND", details={"reason": "not_a_directory"},
                )
        else:
            directory = root
        meta = agent_workspace.save_upload_file(
            root, name=name, source_path=incoming.path, directory=directory,
            max_bytes=max_bytes,
        )
        rel = str(meta["path"])
        workspace.sync_up(rel)
        from polyopus.platform.storage import sha256_file

        content_type = (
            incoming.fields.get("contentType")
            or incoming.fields.get("content_type")
            or incoming.content_type
        )
        _link_workspace_document(
            conn, user, workspace, rel,
            filename=str(meta.get("name") or Path(rel).name),
            sha256=sha256_file(incoming.path),
            size=int(str(meta.get("size") or incoming.path.stat().st_size)),
            mime=str(content_type or mimetypes.guess_type(name)[0]
                     or "application/octet-stream"),
            source="workspace.upload",
        )
        storage_scope.record_scope_change(
            conn, tenant_id=user.tenant_id, scope=workspace, rel=rel,
            source="workspace.upload",
        )
        conn.commit()
        meta["contentType"] = (
            content_type
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        )
        return meta
    finally:
        incoming.cleanup()


@router.delete("/uploads")
def delete_upload(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    path: str = Query(min_length=1, max_length=500),
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    normalized = path.replace("\\", "/")
    if not normalized.startswith(f"{UPLOADS_DIR}/"):
        raise AppError("FORBIDDEN", details={"reason": "not_an_upload"})
    workspace = _scope(request, conn, user, scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    target = _resolve(root, path)
    if not target.is_file():
        raise AppError("NOT_FOUND", details={"reason": "not_a_file"})
    from polyopus.domains.documents import service as document_service

    document_service.unlink_workspace_prefix(
        conn, tenant_id=user.tenant_id, scope_key=workspace.scope_key,
        rel=normalized,
    )
    storage_scope.record_scope_delete_path(
        conn, tenant_id=user.tenant_id, scope=workspace, target=target,
        rel=normalized, source="workspace.delete_upload",
    )
    workspace.delete(normalized)
    target.unlink(missing_ok=True)
    conn.commit()
    return {"ok": True, "path": path}


@router.post("/folder", status_code=201)
def create_folder(
    body: WorkspaceFolderBody,
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = _scope(request, conn, user, body.scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    target = _mutation_target(root, body.path)
    if target == root:
        raise AppError("VALIDATION_FAILED", details={"field": "path"})
    if target.exists():
        raise AppError("CONFLICT", details={"reason": "exists", "path": body.path})
    if not target.parent.is_dir():
        raise AppError("NOT_FOUND", details={"reason": "parent_missing"})
    target.mkdir()
    workspace.mkdir(target.relative_to(root).as_posix())
    _audit(conn, user, "workspace.mkdir", body.path)
    return _entry(root, target)


@router.post("/rename")
def rename_entry(
    body: WorkspaceRenameBody,
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = _scope(request, conn, user, body.scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    source_rel = _clean_rel(body.from_path, "fromPath")
    if source_rel in PROTECTED_ROOTS:
        raise AppError("FORBIDDEN", details={"reason": "managed_directory"})
    source = _mutation_target(root, source_rel, "fromPath")
    if source == root or not source.exists():
        raise AppError("NOT_FOUND", details={"reason": "not_found"})
    target = _mutation_target(root, body.to_path, "toPath")
    if target == root:
        raise AppError("VALIDATION_FAILED", details={"field": "toPath"})
    if target.exists():
        raise AppError("CONFLICT", details={"reason": "exists", "path": body.to_path})
    if target.is_relative_to(source):
        raise AppError("VALIDATION_FAILED", details={"field": "toPath"})
    if not target.parent.is_dir():
        raise AppError("NOT_FOUND", details={"reason": "parent_missing"})
    target_rel = target.relative_to(root).as_posix()
    storage_scope.record_scope_delete_path(
        conn, tenant_id=user.tenant_id, scope=workspace, target=source,
        rel=source_rel, source="workspace.rename",
    )
    if workspace.kind == "s3":
        workspace.rename(source_rel, target_rel)
    else:
        source.rename(target)
    from polyopus.domains.documents import service as document_service

    document_service.rename_workspace_path(
        conn, tenant_id=user.tenant_id, scope_key=workspace.scope_key,
        old_rel=source_rel, new_rel=target_rel,
    )
    storage_scope.record_scope_path_upserts(
        conn, tenant_id=user.tenant_id, scope=workspace, target=target,
        rel=target_rel, source="workspace.rename",
    )
    _audit(
        conn, user, "workspace.rename", source_rel,
        {"to": target_rel},
    )
    return _entry(root, target)


@router.delete("/file")
def delete_entry(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    path: str = Query(min_length=1, max_length=500),
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = _scope(request, conn, user, scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    rel = _clean_rel(path)
    if rel in PROTECTED_ROOTS:
        raise AppError("FORBIDDEN", details={"reason": "managed_directory"})
    target = _mutation_target(root, rel)
    if target == root or not target.exists():
        raise AppError("NOT_FOUND", details={"reason": "not_found"})
    storage_scope.record_scope_delete_path(
        conn, tenant_id=user.tenant_id, scope=workspace, target=target,
        rel=rel, source="workspace.delete",
    )
    if workspace.kind == "s3":
        workspace.delete(rel)
    elif target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    from polyopus.domains.documents import service as document_service

    document_service.unlink_workspace_prefix(
        conn, tenant_id=user.tenant_id, scope_key=workspace.scope_key, rel=rel,
    )
    _audit(conn, user, "workspace.delete", rel)
    return {"ok": True, "path": rel}


@router.post("/tidy-root")
def tidy_root(
    request: Request,
    scope: str = Query(default="user", max_length=120),
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Move loose files in the scope root into outputs/ (refs updated)."""
    workspace = _scope(request, conn, user, scope)
    storage_scope.assert_scope_writes_allowed(conn, tenant_id=user.tenant_id)
    workspace.ensure_ready()
    root = workspace.path
    output = root / "outputs"
    output.mkdir(exist_ok=True)
    moved: list[dict[str, object]] = []
    for path in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file() or path.name.startswith("."):
            continue
        target = _unique_target(output, path.name)
        old_ref = path.name
        new_ref = target.relative_to(root).as_posix()
        size = path.stat().st_size
        storage_scope.record_scope_delete_path(
            conn, tenant_id=user.tenant_id, scope=workspace, target=path,
            rel=old_ref, source="workspace.tidy_root",
        )
        if workspace.kind == "s3":
            workspace.rename(old_ref, new_ref)
        else:
            os.replace(path, target)
        storage_scope.record_scope_change(
            conn, tenant_id=user.tenant_id, scope=workspace, rel=new_ref,
            source="workspace.tidy_root",
        )
        from polyopus.domains.documents import service as document_service

        document_service.rename_workspace_path(
            conn, tenant_id=user.tenant_id, scope_key=workspace.scope_key,
            old_rel=old_ref, new_rel=new_ref,
        )
        agent_scope = scope.startswith("agent:")
        owner_filter = (
            " AND thread_id IN (SELECT thread_id FROM threads"
            " WHERE tenant_id = ? AND owner_id = ?"
            + (" AND agent_id = ?" if agent_scope else "") + ")"
        )
        params: tuple[object, ...] = (new_ref, old_ref, user.tenant_id, user.tenant_id, user.user_id)
        if agent_scope:
            params += (scope.split(":", 1)[1],)
        conn.execute(
            "UPDATE artifacts SET ref = ? WHERE ref = ? AND kind = 'file'"
            " AND tenant_id = ?" + owner_filter,
            params,
        )
        moved.append({"from": old_ref, "to": new_ref, "size": size})
    if moved:
        conn.commit()
        audit.record(
            conn, tenant_id=user.tenant_id, action="workspace.tidy_root",
            result="ok", actor_id=user.user_id, resource_type="workspace",
            resource_id="workspace", detail={"moved": len(moved)},
        )
    return {"moved": moved}
