"""Fast flood-impact report detection for chat / knowledge uploads."""

from __future__ import annotations

from pathlib import Path

_NAME_HINTS = ("洪评", "防洪评价", "洪水影响评价", "洪评报告")
_TEXT_HINTS = ("防洪评价报告", "洪水影响评价", "洪评报告", "防洪评价")


def _pdf_head_text(data: bytes | None, source_path: Path | None) -> str:
    try:
        import importlib

        pymupdf = importlib.import_module("pymupdf")
        if data is not None:
            doc = pymupdf.open(stream=data, filetype="pdf")
        elif source_path is not None and source_path.is_file():
            doc = pymupdf.open(source_path)
        else:
            return ""
        try:
            parts: list[str] = []
            for index, page in enumerate(doc):
                if index >= 3:
                    break
                parts.append(str(page.get_text("text") or ""))
            return "\n".join(parts)
        finally:
            doc.close()
    except Exception:  # noqa: BLE001 - detection is best effort
        return ""


def is_flood_report(
    filename: str,
    mime: str = "",
    *,
    data: bytes | None = None,
    source_path: Path | None = None,
) -> bool:
    name = f"{Path(str(filename or '')).stem} {filename}".lower()
    if any(hint in name for hint in _NAME_HINTS):
        return True
    suffix = Path(str(filename or "")).suffix.lower()
    is_pdf = (
        suffix == ".pdf" or "pdf" in str(mime or "").lower()
        or (data is not None and data.lstrip().startswith(b"%PDF-"))
        or (source_path is not None and source_path.suffix.lower() == ".pdf")
    )
    if not is_pdf:
        return False
    head = _pdf_head_text(data, source_path)
    return any(hint in head for hint in _TEXT_HINTS)


__all__ = ["is_flood_report"]
