"""Streaming multipart upload helpers for large files.

Starlette spools incoming multipart file parts to a spooled temporary file;
this module copies the selected upload to a managed temporary file in bounded
chunks so large uploads never materialize in Python memory. Callers must delete
``IncomingUpload.path`` when finished (``cleanup()``).
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException

from polyopus.platform.errors import AppError

_CHUNK_SIZE = 1024 * 1024
_PREFERRED_FIELDS = ("file", "attachment", "document", "upload")
# Metadata fields in multipart bodies are small; the cap applies per text part.
_MAX_FIELD_BYTES = 1024 * 1024


@dataclass
class IncomingUpload:
    path: Path
    size: int
    filename: str
    content_type: str | None
    fields: dict[str, str] = field(default_factory=dict)

    def cleanup(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


def content_length_exceeds(request: Request, max_bytes: int) -> bool:
    declared = request.headers.get("content-length")
    if not declared or not declared.isdigit():
        return False
    return int(declared) > max_bytes + 1024 * 1024


async def read_multipart_upload(
    request: Request,
    *,
    max_bytes: int,
    temp_dir: Path,
    too_large_code: str,
) -> IncomingUpload:
    """Parse multipart form-data and spool the selected file to ``temp_dir``."""
    if content_length_exceeds(request, max_bytes):
        raise AppError(too_large_code, details={"limit": max_bytes})
    try:
        form = await request.form(
            max_files=16,
            max_fields=32,
            max_part_size=_MAX_FIELD_BYTES,
        )
    except MultiPartException as exc:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "file", "reason": "multipart"},
        ) from exc

    temp_path: Path | None = None
    try:
        fields: dict[str, str] = {}
        files: list[tuple[str, UploadFile]] = []
        for key, value in form.multi_items():
            if isinstance(value, UploadFile):
                files.append((str(key), value))
            elif isinstance(value, str) and key not in fields:
                fields[str(key)] = value
        if not files:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "file", "reason": "required"},
            )
        _name, upload = next(
            (item for item in files if item[0] in _PREFERRED_FIELDS),
            files[0],
        )
        temp_dir.mkdir(parents=True, exist_ok=True)
        handle, raw_name = tempfile.mkstemp(prefix="upload-", dir=temp_dir)
        temp_path = Path(raw_name)
        size = 0
        try:
            with os.fdopen(handle, "wb") as out:
                while True:
                    chunk = await upload.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise AppError(
                            too_large_code, details={"limit": max_bytes},
                        )
                    out.write(chunk)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            temp_path = None
            raise
        filename = str(upload.filename or "").strip() or "file"
        return IncomingUpload(
            path=temp_path,
            size=size,
            filename=filename,
            content_type=upload.content_type,
            fields=fields,
        )
    finally:
        await form.close()


__all__ = [
    "IncomingUpload",
    "content_length_exceeds",
    "read_multipart_upload",
]
