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

from polyopus.domains.reports import ocr as report_ocr
from polyopus.platform.errors import AppError

CHUNK_CHARS = 9_000
_WS = re.compile(r"\s+")


@dataclass
class ParsedPage:
    page: int
    text: str
    tables: list[list[list[str]]] = field(default_factory=list)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    ocr: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page, "text": self.text,
            "tables": self.tables, "blocks": self.blocks,
            "ocr": self.ocr,
        }


@dataclass
class ParsedReport:
    filename: str
    sha256: str
    mime: str
    size: int
    pages: list[ParsedPage]
    parser: str = "pymupdf"
    anchor_mode: str = "page"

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
            "anchorMode": self.anchor_mode,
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
                blocks=[
                    dict(block) for block in item.get("blocks") or []
                    if isinstance(block, dict)
                ],
                ocr=bool(item.get("ocr", False)),
            ))
        return cls(
            filename=str(data.get("filename") or "report"),
            sha256=str(data.get("sha256") or ""),
            mime=str(data.get("mime") or ""),
            size=int(data.get("size") or 0),
            pages=pages,
            parser=str(data.get("parser") or "pymupdf"),
            anchor_mode=str(data.get("anchorMode") or "page"),
        )


def _clean_cell(value: Any) -> str:
    return _WS.sub(" ", str(value or "")).strip()


def _box(value: Any) -> list[float] | None:
    try:
        values = list(value)
    except TypeError:
        return None
    if len(values) < 4:
        return None
    try:
        return [round(float(item), 2) for item in values[:4]]
    except (TypeError, ValueError):
        return None


def _heading_like(text: str) -> bool:
    first_line = next(
        (line.strip() for line in text.splitlines() if line.strip()), "",
    )
    if not first_line or len(first_line) > 80:
        return False
    return bool(re.match(
        r"^(?:#{1,6}\s+|第[一二三四五六七八九十百0-9]+[章节部分]|"
        r"[0-9]+(?:[.．][0-9]+)*[.．、\s])",
        first_line,
    ))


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
        # P1-09: no silent table loss after a page threshold. A long report
        # pays the table-grid pass on every page; tables are part of the
        # evidence contract, not an optional preview optimization.
        scan_tables = page_count > 0
        for index, page in enumerate(doc, 1):
            text = str(page.get_text("text") or "").strip()
            tables: list[list[list[str]]] = []
            blocks: list[dict[str, Any]] = []
            try:
                raw_text_blocks = list(page.get_text("blocks", sort=True) or [])
            except Exception:  # noqa: BLE001 - text blocks are best effort
                raw_text_blocks = []
            for raw_block in raw_text_blocks:
                if not isinstance(raw_block, (list, tuple)) or len(raw_block) < 5:
                    continue
                block_type = int(raw_block[6]) if len(raw_block) > 6 else 0
                block_text = str(raw_block[4] or "").strip()
                if block_type != 0 or not block_text:
                    continue
                blocks.append({
                    "type": "heading" if _heading_like(block_text) else "paragraph",
                    "page": index,
                    "bbox": _box(raw_block[:4]),
                    "text": block_text,
                })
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
                table_no = len(tables)
                table_bbox = _box(getattr(table, "bbox", None))
                cell_boxes: list[list[list[float] | None]] = []
                try:
                    for table_row in getattr(table, "rows", []) or []:
                        cell_boxes.append([
                            _box(cell) for cell in (
                                getattr(table_row, "cells", []) or []
                            )
                        ])
                except Exception:  # noqa: BLE001 - cell boxes are best effort
                    cell_boxes = []
                cells: list[dict[str, Any]] = []
                for row_no, row in enumerate(normalized):
                    for col_no, cell in enumerate(row):
                        if not cell:
                            continue
                        box = None
                        if row_no < len(cell_boxes) and col_no < len(cell_boxes[row_no]):
                            box = cell_boxes[row_no][col_no]
                        cells.append({
                            "row": row_no, "col": col_no,
                            "text": cell, "bbox": box,
                        })
                blocks.append({
                    "type": "table",
                    "page": index,
                    "tableId": f"p{index}-t{table_no}",
                    "bbox": table_bbox,
                    "rows": normalized,
                    "cells": cells,
                })
                rendered = _table_markdown(normalized, table_no)
                if rendered:
                    table_texts.append(rendered)
            if table_texts:
                text = (text + "\n\n" + "\n\n".join(table_texts)).strip()
            ocr_used = False
            try:
                page_images = list(page.get_images(full=True) or [])
            except Exception:  # noqa: BLE001 - image probe is best effort
                page_images = []
            needs_ocr = bool(
                report_ocr.available()
                and (
                    not text.strip()
                    or (page_images and len(text.strip()) < 40)
                )
            )
            if needs_ocr:
                try:
                    pixmap = page.get_pixmap(
                        matrix=pymupdf.Matrix(2, 2), alpha=False,
                    )
                    ocr_text = report_ocr.recognize(
                        pixmap.tobytes("png"), page=index,
                    ).strip()
                except Exception:  # noqa: BLE001 - coverage warning remains
                    ocr_text = ""
                if ocr_text:
                    ocr_used = True
                    text = (
                        f"{text}\n{ocr_text}".strip()
                        if text.strip() else ocr_text
                    )
                    blocks.append({
                        "type": "paragraph",
                        "page": index,
                        "bbox": _box([
                            0, 0,
                            float(getattr(page.rect, "width", 0) or 0),
                            float(getattr(page.rect, "height", 0) or 0),
                        ]),
                        "text": ocr_text,
                        "ocr": True,
                    })
            pages.append(ParsedPage(
                page=index, text=text, tables=tables, blocks=blocks,
                ocr=ocr_used,
            ))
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
    body = root.find(f"{ns}body")
    children = list(body) if body is not None else list(root.iter(f"{ns}p"))
    paragraphs: list[str] = []
    blocks: list[dict[str, Any]] = []
    table_number = 0
    paragraph_number = 0
    for child in children:
        if child.tag == f"{ns}p":
            pieces: list[str] = []
            for node in child.iter():
                if node.tag == f"{ns}t" and node.text:
                    pieces.append(node.text)
                elif node.tag == f"{ns}tab":
                    pieces.append("\t")
            line = "".join(pieces).strip()
            if not line:
                continue
            paragraph_number += 1
            paragraphs.append(line)
            style_node = child.find(f"{ns}pPr/{ns}pStyle")
            style = str(
                style_node.get(f"{ns}val") if style_node is not None else ""
            ).lower()
            blocks.append({
                "type": (
                    "heading" if (
                        "heading" in style or "title" in style
                        or _heading_like(line)
                    ) else "paragraph"
                ),
                "page": 1,
                "anchor": f"p{paragraph_number}",
                "headingLevel": style or None,
                "bbox": None,
                "text": line,
            })
        elif child.tag == f"{ns}tbl":
            table_number += 1
            rows: list[list[str]] = []
            cells: list[dict[str, Any]] = []
            for row_no, row_node in enumerate(child.findall(f"{ns}tr")):
                row: list[str] = []
                for col_no, cell_node in enumerate(row_node.findall(f"{ns}tc")):
                    text = " ".join(
                        str(node.text or "") for node in cell_node.iter()
                        if node.tag == f"{ns}t"
                    ).strip()
                    row.append(text)
                    if text:
                        cells.append({
                            "row": row_no, "col": col_no,
                            "text": text, "bbox": None,
                            "anchor": f"t{table_number}-r{row_no}-c{col_no}",
                        })
                if any(row):
                    rows.append(row)
            if rows:
                paragraphs.append(_table_markdown(rows, table_number))
                blocks.append({
                    "type": "table",
                    "page": 1,
                    "anchor": f"t{table_number}",
                    "tableId": f"t{table_number}",
                    "bbox": None,
                    "rows": rows,
                    "cells": cells,
                })
    text = "\n\n".join(paragraphs)
    return [ParsedPage(page=1, text=text, blocks=blocks)]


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
        anchor_mode = "page"
    elif suffix == ".docx" or "wordprocessingml" in mime_lower:
        pages = _parse_docx(data)
        parsed_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        parser = "docx"
        anchor_mode = "paragraph"
    elif suffix in (".md", ".markdown", ".txt") or mime_lower.startswith("text/"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AppError(
                "KB_DOC_PARSE_FAILED",
                details={"reason": "invalid_utf8"},
            ) from exc
        text_blocks = [
            {
                "type": "heading" if _heading_like(line) else "paragraph",
                "page": 1,
                "anchor": f"line{index}",
                "bbox": None,
                "text": line.strip(),
            }
            for index, line in enumerate(text.splitlines(), 1)
            if line.strip()
        ]
        pages = [ParsedPage(page=1, text=text.strip(), blocks=text_blocks)]
        parsed_mime = "text/markdown" if suffix in (".md", ".markdown") else "text/plain"
        parser = "text"
        anchor_mode = "page"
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
        anchor_mode=anchor_mode,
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
