"""CAS-backed chat attachments (LV2-04 / CHAT-008).

Bytes are stored content-addressed under ``<data_dir>/attachments`` (the
database only keeps metadata + sha256 + storage_key), and every attachment
also registers an ``artifacts`` row so task/chat views can cite it. Nothing is
written into the workspace ``inbound/`` directory.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any, cast

from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError

ATTACHMENTS_DIR = "attachments"
MAX_ATTACHMENTS_PER_MESSAGE = 5
MAX_FILENAME_CHARS = 200
ALLOWED_MIME_TYPES = frozenset({
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/tab-separated-values",
    "text/xml",
    "text/yaml",
    "text/x-python",
    "text/javascript",
    "text/typescript",
    "application/json",
    "application/xml",
    "application/yaml",
    "application/pdf",
    "application/zip",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
})
ALLOWED_EXTENSIONS = frozenset({
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".log",
    ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".py", ".ts", ".tsx",
    ".js", ".jsx", ".css", ".html", ".sql", ".sh", ".pdf", ".zip",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".docx", ".xlsx", ".pptx",
})
_DANGEROUS_EXTENSIONS = frozenset({
    ".exe", ".dll", ".bat", ".cmd", ".com", ".msi", ".scr", ".ps1", ".vbs",
    ".jar", ".app", ".apk", ".so", ".dylib",
})
_EXT_MIME_OVERRIDES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".ts": "text/typescript",
    ".tsx": "text/typescript",
    ".js": "text/javascript",
    ".jsx": "text/javascript",
    ".jsonl": "application/json",
    ".log": "text/plain",
    ".sh": "text/plain",
    ".sql": "text/plain",
}
_SAFE_NAME = re.compile(r"[\x00-\x1f\x7f]")


def _now() -> int:
    return int(time.time())


def clean_filename(raw: str) -> str:
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _SAFE_NAME.sub("", name).strip().strip(".")
    if len(name) > MAX_FILENAME_CHARS:
        suffix = Path(name).suffix[:16]
        name = name[: MAX_FILENAME_CHARS - len(suffix)] + suffix
    return name or "file"


def resolve_mime(filename: str, declared: str | None) -> str:
    mime = (declared or "").split(";", 1)[0].strip().lower()
    ext = Path(filename).suffix.lower()
    if not mime or mime == "application/octet-stream":
        mime = _EXT_MIME_OVERRIDES.get(ext) or mimetypes.guess_type(filename)[0] or ""
    return mime.lower()


def validate_type(filename: str, mime: str) -> None:
    ext = Path(filename).suffix.lower()
    if ext in _DANGEROUS_EXTENSIONS:
        raise AppError(
            "ATTACHMENT_UNSUPPORTED_TYPE",
            details={"name": filename, "mime": mime or "unknown"},
        )
    if mime not in ALLOWED_MIME_TYPES or ext not in ALLOWED_EXTENSIONS:
        raise AppError(
            "ATTACHMENT_UNSUPPORTED_TYPE",
            details={"name": filename, "mime": mime or "unknown"},
        )


def _root(data_dir: Path | str) -> Path:
    root = Path(data_dir).expanduser().resolve() / ATTACHMENTS_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def _blob_path(data_dir: Path | str, storage_key: str) -> Path:
    root = _root(data_dir)
    target = (root / storage_key).resolve()
    if not target.is_relative_to(root):
        raise AppError("NOT_FOUND", details={"reason": "invalid_storage_key"})
    return target


def store_blob(data_dir: Path | str, data: bytes) -> tuple[str, str]:
    """Write bytes into the CAS (idempotent); returns (sha256, storage_key)."""
    sha = hashlib.sha256(data).hexdigest()
    storage_key = f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"
    target = _blob_path(data_dir, storage_key)
    if target.is_file():
        return sha, storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return sha, storage_key


def _view(row: sqlite3.Row) -> dict[str, Any]:
    attachment_id = str(row["attachment_id"])
    return {
        "id": attachment_id,
        "attachmentId": attachment_id,
        "name": str(row["filename"]),
        "filename": str(row["filename"]),
        "mime": str(row["mime"]),
        "size": int(row["size"]),
        "sha256": str(row["sha256"]),
        "url": f"/api/v1/attachments/{attachment_id}",
        "threadId": row["thread_id"],
        "messageId": row["message_id"],
        "status": str(row["status"]),
        "ownerId": str(row["owner_id"] or "") if "owner_id" in row.keys() else "",
        "createdAt": int(row["created_at"]),
    }


def _artifact_id_for(
    conn: sqlite3.Connection, tenant_id: object, attachment_id: str,
) -> str | None:
    row = conn.execute(
        "SELECT artifact_id FROM artifacts"
        " WHERE tenant_id = ? AND ref = ? ORDER BY id DESC LIMIT 1",
        (str(tenant_id), f"attachment://{attachment_id}"),
    ).fetchone()
    return str(row[0]) if row is not None else None


def create_attachment(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    data: bytes,
    filename: str,
    mime: str | None = None,
    thread_id: str | None = None,
    data_dir: Path | str,
    max_bytes: int,
    actor_id: str | None = None,
) -> dict[str, Any]:
    if len(data) > max_bytes:
        raise AppError(
            "ATTACHMENT_TOO_LARGE",
            details={"size": len(data), "limit": max_bytes},
        )
    clean = clean_filename(filename)
    resolved_mime = resolve_mime(clean, mime)
    validate_type(clean, resolved_mime or "application/octet-stream")
    if thread_id:
        exists = conn.execute(
            "SELECT 1 FROM threads WHERE tenant_id = ? AND thread_id = ?"
            " AND deleted_at IS NULL",
            (tenant_id, thread_id),
        ).fetchone()
        if exists is None:
            raise AppError("NOT_FOUND", details={"reason": "hidden"})
    sha, storage_key = store_blob(data_dir, data)
    attachment_id = "af_" + secrets.token_hex(8)
    artifact_id = "ar_" + secrets.token_hex(8)
    kind = (
        "image" if resolved_mime.startswith("image/")
        else "pdf" if resolved_mime == "application/pdf"
        else "file"
    )
    now = _now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO attachments"
            " (tenant_id, attachment_id, thread_id, owner_id, message_id,"
            "  filename, mime, size, sha256, storage_key, status, created_at)"
            " VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 'ready', ?)",
            (
                tenant_id, attachment_id, thread_id, actor_id or "", clean,
                resolved_mime, len(data), sha, storage_key, now,
            ),
        )
        conn.execute(
            "INSERT INTO artifacts"
            " (artifact_id, tenant_id, thread_id, turn_id, run_id, kind, ref,"
            "  mime, size, sha256, created_at)"
            " VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?)",
            (
                artifact_id, tenant_id, thread_id, kind,
                f"attachment://{attachment_id}", resolved_mime, len(data),
                sha, now,
            ),
        )
        from polyopus.domains.audit import service as audit

        audit.record(
            conn,
            tenant_id=tenant_id,
            action="attachment.upload",
            result="ok",
            actor_id=actor_id,
            resource_type="attachment",
            resource_id=attachment_id,
            detail={
                "name": clean,
                "mime": resolved_mime,
                "size": len(data),
                "sha256": sha,
            },
        )
    row = conn.execute(
        "SELECT * FROM attachments WHERE attachment_id = ? AND tenant_id = ?",
        (attachment_id, tenant_id),
    ).fetchone()
    assert row is not None
    out = _view(row)
    out["artifactId"] = artifact_id
    return out


def get_row(
    conn: sqlite3.Connection, *, tenant_id: str, attachment_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM attachments WHERE tenant_id = ? AND attachment_id = ?",
        (tenant_id, attachment_id),
    ).fetchone()
    if row is None or str(row["status"]) != "ready":
        raise AppError("NOT_FOUND", details={"attachmentId": attachment_id})
    return cast(sqlite3.Row, row)


def attachment_view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    out = _view(row)
    artifact_id = _artifact_id_for(
        conn, row["tenant_id"], str(row["attachment_id"]),
    )
    if artifact_id:
        out["artifactId"] = artifact_id
    return out


def download_path(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    data_dir: Path | str,
) -> Path:
    target = _blob_path(data_dir, str(row["storage_key"]))
    if not target.is_file():
        raise AppError(
            "NOT_FOUND", details={"reason": "blob_missing"},
        )
    return target


def ensure_thread_attachments(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    attachment_ids: list[str],
) -> list[dict[str, Any]]:
    """Validate + bind upload ids for one outgoing user message."""
    if not attachment_ids:
        return []
    unique: list[str] = []
    for raw in attachment_ids:
        item = str(raw or "").strip()
        if not item:
            continue
        if item not in unique:
            unique.append(item)
    if len(unique) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "attachments", "maxItems": MAX_ATTACHMENTS_PER_MESSAGE},
        )
    out: list[dict[str, Any]] = []
    for attachment_id in unique:
        row = get_row(
            conn, tenant_id=tenant_id, attachment_id=attachment_id,
        )
        bound = str(row["thread_id"] or "")
        if bound and bound != thread_id:
            raise AppError(
                "NOT_FOUND", details={"attachmentId": attachment_id},
            )
        out.append(attachment_view(conn, row))
    return out


def bind_attachments(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    message_id: str,
    turn_id: str | None = None,
    attachment_ids: list[str],
) -> list[dict[str, Any]]:
    """Bind validated attachments to a message and return display blocks."""
    rows = ensure_thread_attachments(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        attachment_ids=attachment_ids,
    )
    if not rows:
        return []
    block_meta = {
        item["attachmentId"]: item for item in rows
    }
    with transaction(conn):
        for attachment_id in block_meta:
            conn.execute(
                "UPDATE attachments SET thread_id = ?, message_id = ?"
                " WHERE tenant_id = ? AND attachment_id = ?",
                (thread_id, message_id, tenant_id, attachment_id),
            )
            conn.execute(
                "UPDATE artifacts SET thread_id = ?, turn_id = COALESCE(?, turn_id)"
                " WHERE tenant_id = ? AND ref = ?",
                (
                    thread_id, turn_id, tenant_id,
                    f"attachment://{attachment_id}",
                ),
            )
    blocks: list[dict[str, Any]] = []
    for attachment_id, meta in block_meta.items():
        blocks.append({
            "type": "file",
            "attachmentId": attachment_id,
            "fileId": attachment_id,
            "name": meta["name"],
            "filename": meta["name"],
            "mime": meta["mime"],
            "size": meta["size"],
            "sha256": meta["sha256"],
            "url": meta["url"],
        })
    return blocks


def message_blocks(
    *, content: str, attachments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if content:
        blocks.append({"type": "text", "text": content})
    for item in attachments:
        blocks.append({
            "type": "file",
            "attachmentId": item["attachmentId"],
            "fileId": item["attachmentId"],
            "name": item["name"],
            "filename": item["name"],
            "mime": item["mime"],
            "size": item["size"],
            "sha256": item["sha256"],
            "url": item["url"],
        })
    return blocks


def render_content(content: str, raw_blocks: object) -> str:
    """Append attachment references to model/user-visible content."""
    blocks: list[Any]
    if isinstance(raw_blocks, str) and raw_blocks:
        try:
            parsed = json.loads(raw_blocks)
        except ValueError:
            parsed = []
        blocks = parsed if isinstance(parsed, list) else []
    elif isinstance(raw_blocks, list):
        blocks = raw_blocks
    else:
        blocks = []
    lines: list[str] = []
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "file":
            continue
        aid = str(block.get("attachmentId") or block.get("fileId") or "")
        name = str(block.get("name") or block.get("filename") or "file")
        mime = str(block.get("mime") or "application/octet-stream")
        if aid:
            lines.append(
                f"- {name}（attachmentId={aid}，mime={mime}，"
                f"下载 /api/v1/attachments/{aid}）"
            )
    if not lines:
        return content
    header = "附件：\n" + "\n".join(lines)
    return f"{content}\n\n{header}" if content.strip() else header


def ensure_download_access(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    thread_id: str | None,
    viewer_id: str,
) -> None:
    """ACL for GET /attachments/{id}: bound thread view, else uploader-only."""
    if thread_id:
        from polyopus.domains.conversations import service as conversations

        conversations.ensure_access(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            user_id=viewer_id, write=False,
        )
        return
    owner = str(row["owner_id"] or "") if "owner_id" in row.keys() else ""
    if owner and owner != viewer_id:
        raise AppError("NOT_FOUND", details={"reason": "hidden"})


__all__ = [
    "ALLOWED_EXTENSIONS",
    "ALLOWED_MIME_TYPES",
    "ATTACHMENTS_DIR",
    "MAX_ATTACHMENTS_PER_MESSAGE",
    "attachment_view",
    "bind_attachments",
    "clean_filename",
    "create_attachment",
    "download_path",
    "ensure_download_access",
    "ensure_thread_attachments",
    "get_row",
    "message_blocks",
    "render_content",
    "resolve_mime",
    "store_blob",
    "validate_type",
]
