"""Knowledge document text extraction for text, Markdown, PDF and DOCX.

PDF text is extracted from text-layer content streams using only the standard
library (with an optional pypdf fast path when installed). Scanned/image-only
PDFs and complex CID encodings cannot be read without OCR, which remains
explicitly v1.1; callers get `KB_PREREQUISITES_FAILED` with `ocr_required`.
DOCX uses zipfile + XML parsing (headings become Markdown-style headings).
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import io
import re
import threading
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from polyopus.config import Settings
from polyopus.domains.knowledge import ocr
from polyopus.platform.errors import AppError

MAX_DOC_BYTES = 10_000_000
MAX_PDF_STREAM_BYTES = 8_000_000
MAX_PDF_TOTAL_BYTES = 32_000_000
MAX_DOCX_XML_BYTES = 20_000_000
DEFAULT_MAX_PARSE_MEMORY_BYTES = 64_000_000
PARSE_CONCURRENCY = 2
# N-07: bound heavy parsing per process (Octop uses Semaphore(1); we allow 2).
_PARSE_SEMAPHORE = threading.BoundedSemaphore(PARSE_CONCURRENCY)

_KIND_MIME = {
    ".md": ("markdown", "text/markdown"),
    ".markdown": ("markdown", "text/markdown"),
    ".txt": ("text", "text/plain"),
    ".pdf": ("pdf", "application/pdf"),
    ".docx": (
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
}
SUPPORTED_EXTENSIONS = tuple(_KIND_MIME)


@dataclass(frozen=True)
class ExtractedDocument:
    text: str
    mime: str
    size: int
    sha256: str
    ocr_used: bool = False
    ocr_backend: str | None = None


def supported_type(filename: str) -> bool:
    return Path(filename).suffix.lower() in _KIND_MIME


def _resource_error(limit: int, actual: int | None = None) -> AppError:
    return AppError(
        "KB_DOC_PARSE_FAILED",
        message="文档解析内存超限，已标记为 failed(RESOURCE)",
        details={
            "reason": "resource_limit",
            "errorCode": "RESOURCE",
            "limit": limit,
            "actual": actual,
        },
    )


def parse_document(
    filename: str,
    *,
    content: str | None = None,
    content_base64: str | None = None,
    settings: Settings | None = None,
) -> ExtractedDocument:
    """Decode/extract under the per-process parse concurrency + memory budget."""
    limit = int(
        getattr(
            settings, "knowledge_doc_max_memory_bytes",
            DEFAULT_MAX_PARSE_MEMORY_BYTES,
        )
        or DEFAULT_MAX_PARSE_MEMORY_BYTES
    )
    with _PARSE_SEMAPHORE:
        try:
            parsed = _parse_document_impl(
                filename, content=content, content_base64=content_base64,
                settings=settings, memory_limit=limit,
            )
        except MemoryError as exc:
            raise _resource_error(limit) from exc
        estimated = parsed.size + len(parsed.text.encode("utf-8"))
        if estimated > limit:
            raise _resource_error(limit, estimated)
        return parsed


def _parse_document_impl(
    filename: str,
    *,
    content: str | None = None,
    content_base64: str | None = None,
    settings: Settings | None = None,
    memory_limit: int = DEFAULT_MAX_PARSE_MEMORY_BYTES,
) -> ExtractedDocument:
    """Decode and extract one uploaded document into plain/Markdown text."""
    suffix = Path(filename).suffix.lower()
    kind_mime = _KIND_MIME.get(suffix)
    if kind_mime is None:
        raise AppError(
            "KB_UNSUPPORTED_TYPE",
            details={
                "filename": filename,
                "supported": list(SUPPORTED_EXTENSIONS),
            },
        )
    kind, mime = kind_mime
    if kind in ("markdown", "text"):
        if content is None:
            if content_base64 is None:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "content", "reason": "required"},
                )
            raw = _decode_base64(content_base64)
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise AppError(
                    "KB_DOC_PARSE_FAILED",
                    details={"reason": "invalid_utf8", "filename": filename},
                ) from exc
        else:
            raw = content.encode("utf-8")
            text = content
        if len(raw) > MAX_DOC_BYTES:
            raise AppError(
                "KB_DOC_TOO_LARGE",
                details={"limit": MAX_DOC_BYTES, "actual": len(raw)},
            )
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "empty_document", "filename": filename},
            )
        return ExtractedDocument(
            text=text, mime=mime, size=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
        )
    if content_base64 is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "contentBase64", "reason": "required"},
        )
    raw = _decode_base64(content_base64)
    if len(raw) > MAX_DOC_BYTES:
        raise AppError(
            "KB_DOC_TOO_LARGE",
            details={"limit": MAX_DOC_BYTES, "actual": len(raw)},
        )
    ocr_used = False
    ocr_backend: str | None = None
    if kind == "pdf":
        text = _extract_pdf(raw, memory_limit=memory_limit)
    else:
        text = _extract_docx(raw, memory_limit=memory_limit)
    if not text.strip():
        if kind == "pdf":
            try:
                text, ocr_backend = ocr.extract_pdf_ocr(
                    raw, filename, settings=settings,
                )
                ocr_used = True
            except ocr.OcrUnavailable as exc:
                status = ocr.backend_status(settings)
                raise AppError(
                    "KB_PREREQUISITES_FAILED",
                    message=(
                        "PDF 未提取到可读文本（可能是扫描件或使用未支持的编码）；"
                        "OCR 后端未配置或不可用"
                    ),
                    details={
                        "reason": "ocr_required",
                        "filename": filename,
                        "ocr": status,
                        "detail": str(exc),
                    },
                ) from exc
            except ocr.OcrRefused as exc:
                raise AppError(
                    "KB_PREREQUISITES_FAILED",
                    message="OCR 未获得可用文本（疑似拒答/空识别结果），已拒绝入库",
                    details={
                        "reason": "ocr_refused",
                        "filename": filename,
                        "backend": exc.backend,
                        "detail": exc.detail,
                    },
                ) from exc
            except ocr.OcrFailed as exc:
                raise AppError(
                    "KB_PREREQUISITES_FAILED",
                    message="OCR 识别失败，未写入知识库",
                    details={
                        "reason": "ocr_failed",
                        "filename": filename,
                        "backend": exc.backend,
                        "detail": exc.detail,
                    },
                ) from exc
        else:
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "empty_document", "filename": filename},
            )
    if not text.strip():
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "empty_document", "filename": filename},
        )
    return ExtractedDocument(
        text=text, mime=mime, size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        ocr_used=ocr_used, ocr_backend=ocr_backend,
    )


def _decode_base64(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "contentBase64", "reason": "invalid_base64"},
        ) from exc


# ---- DOCX -------------------------------------------------------------------


_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"


def _extract_docx(raw: bytes, *, memory_limit: int = DEFAULT_MAX_PARSE_MEMORY_BYTES) -> str:
    if len(raw) > memory_limit:
        raise _resource_error(memory_limit, len(raw))
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "invalid_docx"},
        ) from exc
    with archive:
        try:
            info = archive.getinfo("word/document.xml")
        except KeyError as exc:
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "missing_document_xml"},
            ) from exc
        if info.file_size > MAX_DOCX_XML_BYTES:
            raise AppError(
                "KB_DOC_TOO_LARGE",
                details={"limit": MAX_DOCX_XML_BYTES},
            )
        try:
            xml = archive.read(info)
            root = ElementTree.fromstring(xml)
        except (KeyError, ElementTree.ParseError, RuntimeError) as exc:
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "invalid_docx_xml"},
            ) from exc
    body = root.find(f"{_W}body")
    if body is None:
        return ""
    blocks: list[str] = []

    def paragraph_text(node: ElementTree.Element) -> str:
        parts: list[str] = []
        for elem in node.iter():
            tag = elem.tag
            if tag == f"{_W}t":
                parts.append(elem.text or "")
            elif tag == f"{_W}tab":
                parts.append("\t")
            elif tag in (f"{_W}br", f"{_W}cr"):
                parts.append("\n")
        return "".join(parts)

    def heading_prefix(node: ElementTree.Element) -> str:
        ppr = node.find(f"{_W}pPr")
        if ppr is None:
            return ""
        style = ppr.find(f"{_W}pStyle")
        if style is None:
            return ""
        name = str(style.get(f"{_W}val") or "").lower().replace(" ", "")
        match = re.match(r"(?:heading|标题)(\d)", name)
        if not match:
            return ""
        level = max(1, min(3, int(match.group(1))))
        return "#" * level + " "

    for child in list(body):
        if child.tag == f"{_W}p":
            text = paragraph_text(child).strip()
            if text:
                prefix = heading_prefix(child)
                blocks.append(
                    "\n".join(
                        f"{prefix}{line}" if line.strip() else ""
                        for line in text.splitlines()
                    )
                )
        elif child.tag == f"{_W}tbl":
            rows = child.findall(f"{_W}tr")
            table_lines: list[str] = []
            for row in rows:
                cells = [
                    " ".join(
                        paragraph_text(p).strip()
                        for p in cell.findall(f"{_W}p")
                        if paragraph_text(p).strip()
                    )
                    for cell in row.findall(f"{_W}tc")
                ]
                if any(cells):
                    table_lines.append("| " + " | ".join(cells) + " |")
            if table_lines:
                blocks.append("\n".join(table_lines))
    return "\n\n".join(blocks).strip()


# ---- PDF --------------------------------------------------------------------


def _extract_pdf(
    raw: bytes, *, memory_limit: int = DEFAULT_MAX_PARSE_MEMORY_BYTES,
) -> str:
    if len(raw) > memory_limit:
        raise _resource_error(memory_limit, len(raw))
    if not raw.lstrip().startswith(b"%PDF-"):
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "invalid_pdf"},
        )
    if b"/Encrypt" in raw:
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "encrypted_pdf"},
        )
    # Use pypdf when present (better font/ToUnicode coverage), otherwise fall
    # back to the stdlib text-layer extractor.
    text = _extract_pdf_with_pypdf(raw)
    if text is not None:
        return text
    return _extract_pdf_stdlib(raw, memory_limit=memory_limit)


def _extract_pdf_with_pypdf(raw: bytes) -> str | None:
    try:
        module: Any = importlib.import_module("pypdf")
        reader_cls = getattr(module, "PdfReader", None)
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    if reader_cls is None:
        return None
    try:
        reader = reader_cls(io.BytesIO(raw))
        pages: list[str] = []
        for page in reader.pages:
            text = str(page.extract_text() or "").strip()
            if text:
                pages.append(text)
        return "\n\n".join(pages).strip()
    except Exception:  # noqa: BLE001 - fall back to stdlib parser
        return None



def _decode_pdf_string(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _read_pdf_literal(data: bytes, start: int) -> tuple[bytes, int]:
    out = bytearray()
    depth = 1
    index = start
    length = len(data)
    escapes = {
        ord("n"): 10, ord("r"): 13, ord("t"): 9,
        ord("b"): 8, ord("f"): 12,
    }
    while index < length and depth:
        byte = data[index]
        if byte == 0x5C:  # backslash
            index += 1
            if index >= length:
                break
            escaped = data[index]
            if escaped in escapes:
                out.append(escapes[escaped])
                index += 1
            elif 0x30 <= escaped <= 0x37:
                digits = bytearray([escaped])
                index += 1
                for _ in range(2):
                    if index < length and 0x30 <= data[index] <= 0x37:
                        digits.append(data[index])
                        index += 1
                    else:
                        break
                out.append(int(digits.decode("ascii"), 8) & 0xFF)
            elif escaped in (10, 13):
                index += 1
                if escaped == 13 and index < length and data[index] == 10:
                    index += 1
            else:
                out.append(escaped)
                index += 1
        elif byte == 0x28:  # (
            depth += 1
            out.append(byte)
            index += 1
        elif byte == 0x29:  # )
            depth -= 1
            index += 1
            if depth:
                out.append(byte)
        else:
            out.append(byte)
            index += 1
    return bytes(out), index


_WHITESPACE = b" \t\r\n\f\x00"
_DELIMITERS = b" \t\r\n\f\x00[]()<>{}/%"


def _parse_pdf_content(data: bytes) -> str:
    out: list[str] = []
    pending: list[str] = []
    index = 0
    length = len(data)

    def emit() -> None:
        if pending:
            text = "".join(pending)
            if text.strip():
                out.append(text)
            pending.clear()

    while index < length:
        byte = data[index]
        if byte in _WHITESPACE:
            index += 1
            continue
        if byte == 0x25:  # % comment
            newline = data.find(b"\n", index)
            index = length if newline < 0 else newline + 1
            continue
        if byte == 0x28:  # literal string (
            raw, index = _read_pdf_literal(data, index + 1)
            pending.append(_decode_pdf_string(raw))
            continue
        if byte == 0x3C and index + 1 < length and data[index + 1] != 0x3C:
            end = data.find(b">", index + 1)
            if end < 0:
                break
            hex_part = re.sub(rb"\s+", b"", data[index + 1:end])
            if len(hex_part) % 2:
                hex_part += b"0"
            try:
                raw = bytes.fromhex(hex_part.decode("ascii"))
            except (ValueError, UnicodeDecodeError):
                raw = b""
            pending.append(_decode_pdf_string(raw))
            index = end + 1
            continue
        if byte in (0x5B, 0x5D):  # [ ]
            index += 1
            continue
        if byte == 0x2F:  # name /Foo
            index += 1
            while index < length and data[index] not in _DELIMITERS:
                index += 1
            emit()
            continue
        start = index
        while index < length and data[index] not in _DELIMITERS:
            index += 1
        if index == start:
            index += 1
            continue
        token = data[start:index]
        if token in (b"Tj", b"TJ", b"'", b'"'):
            if token in (b"'", b'"') and out and not out[-1].endswith("\n"):
                out.append("\n")
            emit()
            out.append("\n")
        elif token in (b"BT", b"ET", b"Td", b"TD", b"Tm", b"T*", b"TL"):
            emit()
            if token in (b"Td", b"TD", b"T*", b"ET") and out and not out[-1].endswith("\n"):
                out.append("\n")
        elif token[:1].isalpha():
            emit()
    emit()
    text = "".join(out)
    lines = [line.rstrip() for line in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_pdf_stdlib(
    raw: bytes, *, memory_limit: int = DEFAULT_MAX_PARSE_MEMORY_BYTES,
) -> str:
    chunks: list[str] = []
    position = 0
    total = 0
    while True:
        start = raw.find(b"stream", position)
        if start < 0:
            break
        after = start + len(b"stream")
        if raw[after:after + 2] == b"\r\n":
            data_start = after + 2
        elif raw[after:after + 1] in (b"\n", b"\r"):
            data_start = after + 1
        else:
            position = after
            continue
        end = raw.find(b"endstream", data_start)
        if end < 0:
            break
        stream_data = raw[data_start:end].rstrip(b"\r\n")
        obj_start = raw.rfind(b"obj", 0, start)
        window_start = obj_start if obj_start >= 0 else max(0, start - 2048)
        dictionary = raw[window_start:start]
        decoded = b""
        if b"/FlateDecode" in dictionary:
            try:
                decompressor = zlib.decompressobj()
                decoded = decompressor.decompress(
                    stream_data, MAX_PDF_STREAM_BYTES,
                )
            except zlib.error:
                decoded = b""
        elif b"/Filter" in dictionary or b"/Image" in dictionary:
            decoded = b""
        else:
            decoded = stream_data[:MAX_PDF_STREAM_BYTES]
        position = end + len(b"endstream")
        if not decoded:
            continue
        total += len(decoded)
        if total > min(MAX_PDF_TOTAL_BYTES, memory_limit):
            raise _resource_error(memory_limit, len(raw) + total)
        if total > MAX_PDF_TOTAL_BYTES:
            break
        if b"BT" in decoded or b"Tj" in decoded or b"TJ" in decoded:
            parsed = _parse_pdf_content(decoded)
            if parsed:
                chunks.append(parsed)
    return "\n\n".join(chunks).strip()


__all__ = [
    "DEFAULT_MAX_PARSE_MEMORY_BYTES",
    "ExtractedDocument",
    "MAX_DOC_BYTES",
    "PARSE_CONCURRENCY",
    "SUPPORTED_EXTENSIONS",
    "parse_document",
    "supported_type",
]
