"""P1-09: optional OCR adapter for scanned/mixed flood-impact PDF pages.

The parser only calls OCR when a page has no text layer or is an image-heavy
page with a tiny text layer.  Engine availability is resolved at call time:
rapidocr_onnxruntime (local) or tesseract (pytesseract + CLI).  Without an
engine the parser keeps its explicit no-text coverage warning instead of
silently dropping the page.
"""

from __future__ import annotations

import importlib
import importlib.util
import io
import os
import shutil
from typing import Any

_ENV = "POLY_REPORT_OCR_ENGINE"


def configured_engine() -> str:
    return os.environ.get(_ENV, "").strip().lower()


def backend_name() -> str:
    requested = configured_engine()
    if requested in ("off", "none", "disabled"):
        return ""
    if requested in ("", "auto"):
        if importlib.util.find_spec("rapidocr_onnxruntime"):
            return "rapidocr"
        if (
            importlib.util.find_spec("pytesseract")
            and shutil.which("tesseract")
        ):
            return "tesseract"
        return ""
    if requested == "rapidocr":
        return "rapidocr" if importlib.util.find_spec("rapidocr_onnxruntime") else ""
    if requested == "tesseract":
        ok = (
            importlib.util.find_spec("pytesseract")
            and bool(shutil.which("tesseract"))
        )
        return "tesseract" if ok else ""
    return ""


def available() -> bool:
    return bool(backend_name())


def _rapidocr(image_bytes: bytes) -> str:
    import numpy as np
    from PIL import Image

    module: Any = importlib.import_module("rapidocr_onnxruntime")
    engine = module.RapidOCR()
    image = np.asarray(Image.open(io.BytesIO(image_bytes)).convert("RGB"))
    result = engine(image)
    rows = result[0] if isinstance(result, tuple) else result
    lines: list[str] = []
    for row in rows or []:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            text = str(row[1] or "").strip()
        elif isinstance(row, dict):
            text = str(row.get("text") or "").strip()
        else:
            text = ""
        if text:
            lines.append(text)
    return "\n".join(lines)


def _tesseract(image_bytes: bytes) -> str:
    import pytesseract  # type: ignore[import-not-found]
    from PIL import Image

    image = Image.open(io.BytesIO(image_bytes))
    language = os.environ.get("POLY_REPORT_OCR_LANG", "chi_sim+eng")
    return str(
        pytesseract.image_to_string(image, lang=language) or "",
    ).strip()


def recognize(image_bytes: bytes, *, page: int = 0) -> str:
    """Return recognized text, or '' when no engine is available/failed."""
    del page
    engine = backend_name()
    if not engine or not image_bytes:
        return ""
    try:
        if engine == "rapidocr":
            return _rapidocr(image_bytes)
        if engine == "tesseract":
            return _tesseract(image_bytes)
    except Exception:  # noqa: BLE001 - OCR is best-effort
        return ""
    return ""


__all__ = [
    "available",
    "backend_name",
    "configured_engine",
    "recognize",
]
