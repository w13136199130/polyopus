"""Page-aware report parser and chunk builder for flood-impact reports.

The general knowledge-base extractor is optimized for text retrieval and caps
documents at 10 MB. Report extraction needs page numbers, tables, captions and
graceful handling of large PDFs, so it keeps its own parser boundary here.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from polyopus.platform.errors import AppError

CHUNK_CHARS = 9_000
# PyMuPDF's find_tables() costs ~0.2-0.9s per page and can scan a 100+ page
# report for over a minute. Plain text extraction already preserves cell text,
# so only spend the table-grid pass on small reports.
_TABLE_SCAN_MAX_PAGES = 20
_WS = re.compile(r"\s+")


@dataclass
class ParsedPage:
    page: int
    text: str
    tables: list[list[list[str]]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"page": self.page, "text": self.text, "tables": self.tables}


@dataclass
class ParsedReport:
    filename: str
    sha256: str
    mime: str
    size: int
    pages: list[ParsedPage]
    parser: str = "pymupdf"

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "sha256": self.sha256,
            "mime": self.mime,
            "size": self.size,
            "parser": self.parser,
            "pageCount": self.page_count,
            "pages": [page.to_dict() for page in self.pages],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParsedReport:
        pages: list[ParsedPage] = []
        for index, item in enumerate(data.get("pages") or []):
            if not isinstance(item, dict):
                continue
            tables: list[list[list[str]]] = []
            for table in item.get("tables") or []:
                if not isinstance(table, list):
                    continue
                rows: list[list[str]] = []
                for row in table:
                    if isinstance(row, list):
                        rows.append([str(cell or "") for cell in row])
                tables.append(rows)
            pages.append(ParsedPage(
                page=int(item.get("page") or index + 1),
                text=str(item.get("text") or ""),
                tables=tables,
            ))
        return cls(
            filename=str(data.get("filename") or "report"),
            sha256=str(data.get("sha256") or ""),
            mime=str(data.get("mime") or ""),
            size=int(data.get("size") or 0),
            pages=pages,
            parser=str(data.get("parser") or "pymupdf"),
        )


def _clean_cell(value: Any) -> str:
    return _WS.sub(" ", str(value or "")).strip()


def _table_markdown(rows: list[list[str]], table_no: int) -> str:
    cleaned = [[_clean_cell(cell) for cell in row] for row in rows if isinstance(row, list)]
    cleaned = [row for row in cleaned if any(row)]
    if not cleaned:
        return ""
    lines = [f"[表格 {table_no}]"]
    for index, row in enumerate(cleaned):
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
        if index == 0:
            lines.append("| " + " | ".join("---" for _ in row) + " |")
    return "\n".join(lines)


def _parse_pdf(data: bytes) -> list[ParsedPage]:
    import importlib

    try:
        pymupdf: Any = importlib.import_module("pymupdf")
    except Exception as exc:  # noqa: BLE001 - optional dependency fallback
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "pdf_parser_missing"},
        ) from exc
    try:
        doc: Any = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "invalid_pdf", "detail": str(exc)[:200]},
        ) from exc
    try:
        if bool(getattr(doc, "needs_pass", False)):
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "encrypted_pdf"},
            )
        pages: list[ParsedPage] = []
        page_count = int(getattr(doc, "page_count", 0) or 0)
        scan_tables = 0 < page_count <= _TABLE_SCAN_MAX_PAGES
        for index, page in enumerate(doc, 1):
            text = str(page.get_text("text") or "").strip()
            tables: list[list[list[str]]] = []
            raw_tables: list[Any] = []
            if scan_tables:
                try:
                    finder = page.find_tables()
                    raw_tables = list(getattr(finder, "tables", []) or [])
                except Exception:  # noqa: BLE001 - tables are best effort
                    raw_tables = []
            table_texts: list[str] = []
            for table_no, table in enumerate(raw_tables, 1):
                try:
                    rows = table.extract()
                except Exception:  # noqa: BLE001
                    continue
                normalized = [
                    [_clean_cell(cell) for cell in row]
                    for row in (rows or [])
                    if isinstance(row, list)
                ]
                if not any(any(cell for cell in row) for row in normalized):
                    continue
                tables.append(normalized)
                rendered = _table_markdown(normalized, table_no)
                if rendered:
                    table_texts.append(rendered)
            if table_texts:
                text = (text + "\n\n" + "\n\n".join(table_texts)).strip()
            pages.append(ParsedPage(page=index, text=text, tables=tables))
        if not any(page.text.strip() for page in pages):
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                message="PDF 未提取到可读文本，可能需要 OCR 后再提取",
                details={"reason": "no_text_layer"},
            )
        return pages
    finally:
        doc.close()


def _parse_docx(data: bytes) -> list[ParsedPage]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            xml = archive.read("word/document.xml")
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "invalid_docx", "detail": str(exc)[:200]},
        ) from exc
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "invalid_docx"},
        ) from exc
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    for para in root.iter(f"{ns}p"):
        pieces: list[str] = []
        for node in para.iter():
            if node.tag == f"{ns}t" and node.text:
                pieces.append(node.text)
            elif node.tag == f"{ns}tab":
                pieces.append("\t")
        line = "".join(pieces).strip()
        if line:
            paragraphs.append(line)
    text = "\n\n".join(paragraphs)
    return [ParsedPage(page=1, text=text)]


def parse_report(*, data: bytes, filename: str, mime: str = "") -> ParsedReport:
    """Parse bytes into page-aware report content.

    PDF is the primary path. Markdown/text and DOCX are also accepted for
    lightweight inputs; scanned PDFs without a text layer fail with an explicit
    OCR-required reason instead of silently returning empty content.
    """
    suffix = Path(filename).suffix.lower()
    mime_lower = (mime or "").lower()
    sha = hashlib.sha256(data).hexdigest()
    if suffix == ".pdf" or mime_lower == "application/pdf" or data.lstrip().startswith(b"%PDF-"):
        pages = _parse_pdf(data)
        parsed_mime = "application/pdf"
        parser = "pymupdf"
    elif suffix == ".docx" or "wordprocessingml" in mime_lower:
        pages = _parse_docx(data)
        parsed_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        parser = "docx"
    elif suffix in (".md", ".markdown", ".txt") or mime_lower.startswith("text/"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "invalid_utf8"},
            ) from exc
        pages = [ParsedPage(page=1, text=text.strip())]
        parsed_mime = "text/markdown" if suffix in (".md", ".markdown") else "text/plain"
        parser = "text"
    else:
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "unsupported_type", "filename": filename},
        )
    return ParsedReport(
        filename=filename,
        sha256=sha,
        mime=parsed_mime,
        size=len(data),
        pages=pages,
        parser=parser,
    )


def chunk_pages(report: ParsedReport, *, max_chars: int = CHUNK_CHARS) -> list[dict[str, Any]]:
    """Group pages into bounded LLM chunks while preserving page markers."""
    chunks: list[dict[str, Any]] = []
    current: list[str] = []
    start_page = 1
    end_page = 1
    current_len = 0
    for page in report.pages:
        body = page.text.strip()
        block = f"[[PAGE {page.page}]]\n{body}" if body else f"[[PAGE {page.page}]]"
        if current and current_len + len(block) > max_chars:
            chunks.append({
                "index": len(chunks),
                "pageStart": start_page,
                "pageEnd": end_page,
                "text": "\n\n".join(current),
            })
            current = []
            current_len = 0
        if not current:
            start_page = page.page
        if len(block) > max_chars:
            lines = block.splitlines()
            piece: list[str] = []
            piece_len = 0
            for line in lines:
                if piece and piece_len + len(line) + 1 > max_chars:
                    chunks.append({
                        "index": len(chunks),
                        "pageStart": page.page,
                        "pageEnd": page.page,
                        "text": "\n".join(piece),
                    })
                    piece = []
                    piece_len = 0
                piece.append(line)
                piece_len += len(line) + 1
            if piece:
                current = ["\n".join(piece)]
                current_len = len(current[0])
                start_page = page.page
                end_page = page.page
            continue
        current.append(block)
        current_len += len(block)
        end_page = page.page
    if current:
        chunks.append({
            "index": len(chunks),
            "pageStart": start_page,
            "pageEnd": end_page,
            "text": "\n\n".join(current),
        })
    return chunks


def page_texts(report: ParsedReport) -> dict[int, str]:
    return {page.page: page.text for page in report.pages}


__all__ = [
    "CHUNK_CHARS",
    "ParsedPage",
    "ParsedReport",
    "chunk_pages",
    "page_texts",
    "parse_report",
]
