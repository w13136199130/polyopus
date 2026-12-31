"""CAS-backed chat attachments (LV2-04 / CHAT-008).

Bytes are stored content-addressed under ``<data_dir>/attachments`` (the
database only keeps metadata + sha256 + storage_key), and every attachment
also registers an ``artifacts`` row so task/chat views can cite it. Nothing is
written into the workspace ``inbound/`` directory.
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import secrets
import sqlite3
import time
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from polyopus.domains.storage import barrier, outbox
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.storage import (
    BlobStorage,
    LocalBlobStorage,
    S3BlobStorage,
    sha256_file,
)

ATTACHMENTS_DIR = "attachments"
MAX_ATTACHMENTS_PER_MESSAGE = 5
MAX_FILENAME_CHARS = 200
# O-20: images keep the original blob; a <=2048px display derivative is stored
# in the CAS and used for chat thumbnails and vision requests.
IMAGE_MAX_EDGE = 2048
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_FORMAT_MIME = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "GIF": "image/gif",
    "WEBP": "image/webp",
}
IMAGE_MIME_FORMAT = {value: key for key, value in IMAGE_FORMAT_MIME.items()}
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


def _process_image(
    data: bytes, *, filename: str, mime: str,
) -> dict[str, Any]:
    """Validate real image content/dimensions and build a display derivative.

    Returns width/height/resized plus optional display_bytes/display_mime.
    Pillow is imported lazily; if unavailable the original is kept as-is.
    """
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        return {
            "width": None, "height": None, "resized": False,
            "display_bytes": None, "display_mime": None,
        }
    _ = UnidentifiedImageError
    try:
        with Image.open(BytesIO(data)) as probe:
            width, height = int(probe.size[0]), int(probe.size[1])
            detected = str(probe.format or "").upper()
    except Exception as exc:  # noqa: BLE001 - includes bomb/truncated images
        raise AppError(
            "ATTACHMENT_UNSUPPORTED_TYPE",
            details={
                "name": filename, "mime": mime,
                "reason": "invalid_image",
            },
        ) from exc
    expected = IMAGE_MIME_FORMAT.get(mime)
    if expected is None or detected != expected:
        raise AppError(
            "ATTACHMENT_UNSUPPORTED_TYPE",
            details={
                "name": filename, "mime": mime,
                "reason": "mime_mismatch",
                "detected": detected or "unknown",
            },
        )
    if width <= 0 or height <= 0 or width * height > IMAGE_MAX_PIXELS:
        raise AppError(
            "ATTACHMENT_TOO_LARGE",
            details={
                "reason": "image_pixels", "width": width, "height": height,
                "limitPixels": IMAGE_MAX_PIXELS,
            },
        )
    if max(width, height) <= IMAGE_MAX_EDGE:
        return {
            "width": width, "height": height, "resized": False,
            "display_bytes": None, "display_mime": mime,
        }
    try:
        with Image.open(BytesIO(data)) as opened:
            image: Any = opened
            image.seek(0)
            image.load()
            image.thumbnail(
                (IMAGE_MAX_EDGE, IMAGE_MAX_EDGE), Image.Resampling.LANCZOS,
            )
            has_alpha = image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in image.info
            )
            if mime == "image/jpeg" and not has_alpha:
                out_format, out_mime = "JPEG", "image/jpeg"
                if image.mode not in ("RGB", "L"):
                    image = image.convert("RGB")
                save_kwargs: dict[str, Any] = {"quality": 85, "optimize": True}
            else:
                out_format, out_mime = "PNG", "image/png"
                if image.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                    image = image.convert("RGBA")
                save_kwargs = {"optimize": True}
            buffer = BytesIO()
            image.save(buffer, format=out_format, **save_kwargs)
            return {
                "width": width, "height": height, "resized": True,
                "display_bytes": buffer.getvalue(), "display_mime": out_mime,
            }
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001 - corrupt/unsupported image data
        raise AppError(
            "ATTACHMENT_UNSUPPORTED_TYPE",
            details={
                "name": filename, "mime": mime,
                "reason": "invalid_image",
            },
        ) from exc


def _root(data_dir: Path | str) -> Path:
    root = Path(data_dir).expanduser().resolve() / ATTACHMENTS_DIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def _storage_for(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    data_dir: Path | str,
    settings: Any | None = None,
) -> BlobStorage:
    """Resolve the attachment CAS backend.

    Local default keeps the historical ``<data_dir>/attachments`` layout. If
    the tenant's default storage backend is S3, attachments use the shared
    bucket (with the same local cache path for compatibility).
    """
    try:
        row = conn.execute(
            "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
            (tenant_id,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None and str(row["kind"]) == "s3" and str(row["status"]) == "active":
        from polyopus.domains.storage import objects
        from polyopus.domains.storage import service as storage_service

        config = storage_service.config_of(row)
        bucket = str(config.get("bucket") or "").strip()
        if bucket:
            secret_key = getattr(settings, "secret_key", None)
            if not secret_key:
                from polyopus.config import load_settings

                secret_key = load_settings().secret_key
            client = objects.build_client(
                config,
                storage_service.secret_of(row, str(secret_key)),
            )
            prefix = str(config.get("prefix") or "").strip("/")
            remote_prefix = f"{prefix}/{ATTACHMENTS_DIR}" if prefix else ATTACHMENTS_DIR
            return S3BlobStorage(
                client=client,
                bucket=bucket,
                prefix=remote_prefix,
                cache_root=_root(data_dir),
                backend_id=str(row["backend_id"]),
            )
    return LocalBlobStorage(_root(data_dir))


def store_blob(
    data_dir: Path | str,
    data: bytes,
    *,
    storage: BlobStorage | None = None,
) -> tuple[str, str]:
    """Write bytes into the CAS (idempotent); returns (sha256, storage_key)."""
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    storage_key = f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"
    blob_storage = storage or LocalBlobStorage(_root(data_dir))
    if not blob_storage.exists(storage_key):
        stored = blob_storage.put(storage_key, data)
        return stored.sha256, stored.key
    return sha, storage_key


def store_blob_file(
    data_dir: Path | str,
    source_path: Path,
    *,
    storage: BlobStorage | None = None,
) -> tuple[str, str]:
    """Stream a file into the CAS (idempotent); returns (sha256, storage_key)."""
    source = Path(source_path)
    sha = sha256_file(source)
    storage_key = f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"
    blob_storage = storage or LocalBlobStorage(_root(data_dir))
    if not blob_storage.exists(storage_key):
        stored = blob_storage.put_file(storage_key, source)
        return stored.sha256, stored.key
    return sha, storage_key


def _row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def _view(row: sqlite3.Row) -> dict[str, Any]:
    attachment_id = str(row["attachment_id"])
    url = f"/api/v1/attachments/{attachment_id}"
    resized = bool(_row_get(row, "resized", 0))
    display_storage_key = str(_row_get(row, "display_storage_key", "") or "")
    return {
        "id": attachment_id,
        "attachmentId": attachment_id,
        "name": str(row["filename"]),
        "filename": str(row["filename"]),
        "mime": str(row["mime"]),
        "size": int(row["size"]),
        "sha256": str(row["sha256"]),
        "url": url,
        "displayUrl": f"{url}?display=1" if resized else url,
        "displayMime": str(
            _row_get(row, "display_mime", None) or row["mime"]
        ),
        "displaySize": int(
            _row_get(row, "display_size", None) or row["size"]
        ),
        "displayAvailable": bool(display_storage_key or resized),
        "width": _row_get(row, "width", None),
        "height": _row_get(row, "height", None),
        "resized": resized,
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
    data: bytes | None = None,
    source_path: Path | None = None,
    filename: str,
    mime: str | None = None,
    thread_id: str | None = None,
    data_dir: Path | str,
    max_bytes: int,
    actor_id: str | None = None,
    storage: BlobStorage | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    if data is None and source_path is None:
        raise ValueError("attachment requires data or source_path")
    size = len(data) if data is not None else Path(source_path).stat().st_size  # type: ignore[arg-type]
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    if size > max_bytes:
        raise AppError(
            "ATTACHMENT_TOO_LARGE",
            details={"size": size, "limit": max_bytes},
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
    content_sha = (
        hashlib.sha256(data).hexdigest() if data is not None
        else sha256_file(Path(source_path))  # type: ignore[arg-type]
    )
    owner = actor_id or ""
    existing = conn.execute(
        "SELECT * FROM attachments WHERE tenant_id = ? AND owner_id = ?"
        " AND sha256 = ? AND status = 'ready'"
        " AND (thread_id IS NULL OR thread_id = '' OR thread_id = ?)"
        " ORDER BY id DESC LIMIT 1",
        (tenant_id, owner, content_sha, thread_id or ""),
    ).fetchone()
    if existing is not None:
        document_id = _link_attachment_document(
            conn, cast(sqlite3.Row, existing),
        )
        conn.commit()
        out = attachment_view(conn, cast(sqlite3.Row, existing))
        out["documentId"] = document_id
        out["deduplicated"] = True
        return out
    is_image = resolved_mime.startswith("image/")
    image_info: dict[str, Any] = {
        "width": None, "height": None, "resized": False,
        "display_bytes": None, "display_mime": None,
    }
    if is_image:
        image_bytes = data if data is not None else Path(source_path).read_bytes()  # type: ignore[arg-type]
        image_info = _process_image(image_bytes, filename=clean, mime=resolved_mime)
    blob_storage = storage or _storage_for(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )
    if data is not None:
        sha, storage_key = store_blob(data_dir, data, storage=blob_storage)
    else:
        sha, storage_key = store_blob_file(
            data_dir, Path(source_path), storage=blob_storage,  # type: ignore[arg-type]
        )
    display_key = storage_key
    display_sha = sha
    display_mime = resolved_mime
    display_size = size
    if image_info.get("display_bytes"):
        display_sha, display_key = store_blob(
            data_dir, bytes(image_info["display_bytes"]), storage=blob_storage,
        )
        display_mime = str(image_info["display_mime"] or resolved_mime)
        display_size = len(image_info["display_bytes"])
    attachment_id = "af_" + secrets.token_hex(8)
    artifact_id = "ar_" + secrets.token_hex(8)
    kind = (
        "image" if is_image
        else "pdf" if resolved_mime == "application/pdf"
        else "file"
    )
    now = _now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO attachments"
            " (tenant_id, attachment_id, thread_id, owner_id, message_id,"
            "  filename, mime, size, sha256, storage_key, status, created_at,"
            "  width, height, resized, display_storage_key, display_mime,"
            "  display_size)"
            " VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?, ?, ?, ?)",
            (
                tenant_id, attachment_id, thread_id, actor_id or "", clean,
                resolved_mime, size, sha, storage_key, now,
                image_info.get("width"), image_info.get("height"),
                int(bool(image_info.get("resized"))),
                display_key if is_image else None,
                display_mime if is_image else None,
                display_size if is_image else None,
            ),
        )
        conn.execute(
            "INSERT INTO artifacts"
            " (artifact_id, tenant_id, thread_id, turn_id, run_id, kind, ref,"
            "  mime, size, sha256, created_at)"
            " VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?)",
            (
                artifact_id, tenant_id, thread_id, kind,
                f"attachment://{attachment_id}", resolved_mime, size,
                sha, now,
            ),
        )
        inserted = conn.execute(
            "SELECT * FROM attachments WHERE attachment_id = ?"
            " AND tenant_id = ?",
            (attachment_id, tenant_id),
        ).fetchone()
        assert inserted is not None
        document_id = _link_attachment_document(
            conn, cast(sqlite3.Row, inserted),
        )
        outbox.record_change(
            conn,
            tenant_id=tenant_id,
            category="attachments",
            key=storage_key,
            action="upsert",
            size=size,
            sha256=sha,
            actor_id=actor_id,
            source="attachment.create",
        )
        if display_key != storage_key:
            outbox.record_change(
                conn,
                tenant_id=tenant_id,
                category="attachments",
                key=display_key,
                action="upsert",
                size=display_size,
                sha256=display_sha,
                actor_id=actor_id,
                source="attachment.display",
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
                "size": size,
                "sha256": sha,
                "width": image_info.get("width"),
                "height": image_info.get("height"),
                "resized": bool(image_info.get("resized")),
            },
        )
    row = conn.execute(
        "SELECT * FROM attachments WHERE attachment_id = ? AND tenant_id = ?",
        (attachment_id, tenant_id),
    ).fetchone()
    assert row is not None
    out = _view(row)
    out["artifactId"] = artifact_id
    out["documentId"] = document_id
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
    from polyopus.domains.documents import service as document_service

    document_id = document_service.document_id_for_view(
        conn, tenant_id=str(row["tenant_id"]), kind="attachment",
        view_id=str(row["attachment_id"]),
    )
    if document_id:
        out["documentId"] = document_id
    return out


def _link_attachment_document(
    conn: sqlite3.Connection, row: sqlite3.Row,
) -> str:
    """P1-11: link this attachment/artifact view to its logical Document."""
    from polyopus.domains.documents import service as document_service

    tenant_id = str(row["tenant_id"])
    attachment_id = str(row["attachment_id"])
    document = document_service.ensure_document(
        conn,
        tenant_id=tenant_id,
        sha256=str(row["sha256"]),
        size=int(row["size"] or 0),
        mime=str(row["mime"] or ""),
        filename=str(row["filename"] or ""),
        blob_kind="attachments",
        blob_key=str(row["storage_key"] or ""),
        created_by=str(row["owner_id"] or ""),
    )
    document_id = str(document["documentId"])
    document_service.link_reference(
        conn, tenant_id=tenant_id, document_id=document_id,
        kind="attachment", view_id=attachment_id,
        filename=str(row["filename"] or ""),
        metadata={
            "mime": str(row["mime"] or ""),
            "size": int(row["size"] or 0),
            "threadId": str(row["thread_id"] or ""),
            "storageKey": str(row["storage_key"] or ""),
        },
    )
    artifact_id = _artifact_id_for(conn, tenant_id, attachment_id)
    if artifact_id:
        document_service.link_reference(
            conn, tenant_id=tenant_id, document_id=document_id,
            kind="artifact", view_id=artifact_id,
            filename=str(row["filename"] or ""),
            metadata={"ref": f"attachment://{attachment_id}"},
        )
    return document_id


def download_path(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    data_dir: Path | str,
    variant: str = "original",
    storage: BlobStorage | None = None,
    settings: Any | None = None,
) -> Path:
    key = str(row["storage_key"])
    if variant == "display":
        display_key = str(_row_get(row, "display_storage_key", "") or "")
        if display_key:
            key = display_key
    blob_storage = storage or _storage_for(
        conn, tenant_id=str(row["tenant_id"]), data_dir=data_dir,
        settings=settings,
    )
    try:
        return blob_storage.materialize(key)
    except AppError as exc:
        if exc.code == "NOT_FOUND" and isinstance(blob_storage, S3BlobStorage):
            # Existing local CAS blobs remain readable after switching the
            # default backend to S3; new uploads go to S3.
            try:
                return LocalBlobStorage(_root(data_dir)).materialize(key)
            except AppError:
                pass
        if exc.code == "NOT_FOUND":
            raise AppError(
                "NOT_FOUND", details={"reason": "blob_missing"},
            ) from exc
        raise


def ensure_thread_attachments(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    attachment_ids: list[str],
    owner_id: str = "",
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
        uploader = str(row["owner_id"] or "")
        if not bound and uploader != owner_id:
            # Unbound uploads belong to their uploader until claimed; hide
            # cross-user existence instead of letting another user bind them.
            raise AppError(
                "NOT_FOUND", details={"attachmentId": attachment_id},
            )
        view = attachment_view(conn, row)
        try:
            report_row = conn.execute(
                "SELECT report_id FROM report_documents"
                " WHERE tenant_id = ? AND attachment_id = ?"
                " ORDER BY id DESC LIMIT 1",
                (tenant_id, attachment_id),
            ).fetchone()
            if report_row is not None:
                report_id = str(report_row["report_id"] or report_row[0])
                view["reportId"] = report_id
                run_row = conn.execute(
                    "SELECT run_id FROM report_extraction_runs"
                    " WHERE tenant_id = ? AND report_id = ?"
                    " ORDER BY id DESC LIMIT 1",
                    (tenant_id, report_id),
                ).fetchone()
                if run_row is not None:
                    view["reportRunId"] = str(run_row["run_id"] or run_row[0])
        except sqlite3.Error:
            pass
        out.append(view)
    return out


def bind_attachments(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    message_id: str,
    turn_id: str | None = None,
    attachment_ids: list[str],
    owner_id: str = "",
) -> list[dict[str, Any]]:
    """Bind validated attachments to a message and return display blocks."""
    rows = ensure_thread_attachments(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        attachment_ids=attachment_ids, owner_id=owner_id,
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
            conn.execute(
                "UPDATE report_documents SET thread_id = ?, updated_at = ?"
                " WHERE tenant_id = ? AND attachment_id = ? AND thread_id = ''",
                (thread_id, int(time.time()), tenant_id, attachment_id),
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
            "displayUrl": meta.get("displayUrl", meta["url"]),
            "displayMime": meta.get("displayMime", meta["mime"]),
            "displaySize": meta.get("displaySize", meta["size"]),
            "width": meta.get("width"),
            "height": meta.get("height"),
            "resized": bool(meta.get("resized", False)),
            **(
                {"reportId": meta["reportId"]}
                if meta.get("reportId") else {}
            ),
            **(
                {"reportRunId": meta["reportRunId"]}
                if meta.get("reportRunId") else {}
            ),
        })
    return blocks


def _file_block(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "file",
        "attachmentId": item["attachmentId"],
        "fileId": item["attachmentId"],
        "name": item["name"],
        "filename": item["name"],
        "mime": item["mime"],
        "size": item["size"],
        "sha256": item["sha256"],
        "url": item["url"],
        "displayUrl": item.get("displayUrl", item["url"]),
        "displayMime": item.get("displayMime", item["mime"]),
        "displaySize": item.get("displaySize", item["size"]),
        "width": item.get("width"),
        "height": item.get("height"),
        "resized": bool(item.get("resized", False)),
        **({"reportId": item["reportId"]} if item.get("reportId") else {}),
        **(
            {"reportRunId": item["reportRunId"]}
            if item.get("reportRunId") else {}
        ),
    }


def message_blocks(
    *, content: str, attachments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if content:
        blocks.append({"type": "text", "text": content})
    for item in attachments:
        blocks.append(_file_block(item))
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
            extra = ""
            if block.get("reportId"):
                report_id = str(block.get("reportId"))
                extra += f"，reportId={report_id}"
                if block.get("reportRunId"):
                    run_id = str(block.get("reportRunId"))
                    extra += (
                        f"，reportRunId={run_id}，"
                        f"结果下载 /api/v1/reports/extractions/{run_id}/download?format=md；"
                        "需要进度或结果时调用 report.result"
                    )
                else:
                    extra += (
                        "（已识别为洪评报告）；请按用户意图决定是否调用 "
                        "report.extract：用户要求提取、解析、整理或输出报告内容时调用，"
                        "仅保存或讨论其他问题时不要启动提取"
                    )
            elif block.get("reportRunId"):
                run_id = str(block.get("reportRunId"))
                extra += (
                    f"，reportRunId={run_id}，"
                    f"结果下载 /api/v1/reports/extractions/{run_id}/download?format=md"
                )
            lines.append(
                f"- {name}（attachmentId={aid}，mime={mime}，"
                f"下载 /api/v1/attachments/{aid}{extra}）"
            )
    if not lines:
        return content
    header = "附件：\n" + "\n".join(lines)
    return f"{content}\n\n{header}" if content.strip() else header


def _blocks_of(raw_blocks: object) -> list[Any]:
    if isinstance(raw_blocks, str) and raw_blocks:
        try:
            parsed = json.loads(raw_blocks)
        except ValueError:
            parsed = []
        return parsed if isinstance(parsed, list) else []
    if isinstance(raw_blocks, list):
        return raw_blocks
    return []


def vision_images(
    conn: sqlite3.Connection,
    raw_blocks: object,
    *,
    data_dir: Path | str,
    max_images: int = 0,
    max_image_bytes: int = 4_000_000,
    storage: BlobStorage | None = None,
    settings: Any | None = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """Select display images for a vision-capable model (O-20).

    Always uses the <=2048px display derivative, never the original blob;
    caps the image count and per-image bytes, returning human-readable notes
    for skipped attachments so the model/user knows what was omitted.
    """
    if max_images <= 0:
        return [], []
    images: list[dict[str, str]] = []
    notes: list[str] = []
    for block in _blocks_of(raw_blocks):
        if not isinstance(block, dict) or block.get("type") != "file":
            continue
        mime = str(block.get("mime") or "")
        if not mime.startswith("image/"):
            continue
        aid = str(block.get("attachmentId") or block.get("fileId") or "")
        name = str(block.get("name") or block.get("filename") or "image")
        if not aid:
            continue
        if len(images) >= max_images:
            notes.append(f"{name} 未发送：超过模型单次图片上限（{max_images}）")
            continue
        row = conn.execute(
            "SELECT * FROM attachments WHERE attachment_id = ?"
            " AND status = 'ready'",
            (aid,),
        ).fetchone()
        if row is None:
            notes.append(f"{name} 未发送：附件不存在")
            continue
        display_mime = str(
            _row_get(row, "display_mime", None) or row["mime"] or mime
        )
        if not display_mime.startswith("image/"):
            continue
        try:
            target = download_path(
                conn, row, data_dir=data_dir, variant="display",
                storage=storage, settings=settings,
            )
            payload = target.read_bytes()
        except (OSError, AppError):
            notes.append(f"{name} 未发送：图片文件不可读")
            continue
        if len(payload) > max_image_bytes:
            notes.append(
                f"{name} 未发送：图片 {len(payload)} 字节超过模型限制（{max_image_bytes}）"
            )
            continue
        encoded = base64.b64encode(payload).decode("ascii")
        images.append({
            "attachmentId": aid,
            "name": name,
            "mime": display_mime,
            "dataUrl": f"data:{display_mime};base64,{encoded}",
        })
    return images, notes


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
    "IMAGE_MAX_EDGE",
    "IMAGE_MAX_PIXELS",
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
    "vision_images",
]
