"""Optional OCR backends for scanned PDFs (LV2-06).

Priority is explicit configuration, then in ``auto`` mode: remote OCR service
(JSON upload endpoint protected by ``pinned_http_request``), local PaddleOCR,
local Tesseract. When no backend is available callers keep the honest
``KB_PREREQUISITES_FAILED`` / ``ocr_required`` error. OCR outputs that are
refusal prompts (``请上传清晰图片`` / ``无法识别`` ...) are rejected instead of
being indexed as document text.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

from polyopus import config as app_config
from polyopus.config import Settings
from polyopus.platform.errors import AppError
from polyopus.platform.security import egress


def load_settings() -> Settings:
    """Resolve settings via config (kept as a patchable seam for tests)."""
    return app_config.load_settings()


class OcrUnavailable(RuntimeError):
    """No configured OCR backend can run on this host."""


class OcrRefused(RuntimeError):
    """The OCR backend returned a refusal/empty/garbage result."""

    def __init__(self, reason: str, detail: str = "", backend: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail
        self.backend = backend


class OcrFailed(RuntimeError):
    """A selected OCR backend failed while executing."""

    def __init__(self, backend: str, detail: str = "") -> None:
        super().__init__(detail or backend)
        self.backend = backend
        self.detail = detail


_BACKENDS = ("remote", "paddleocr", "tesseract")

_REFUSAL_PATTERNS = (
    re.compile(r"请.{0,6}(上传|提供).{0,12}(清晰|有效|完整)?.{0,8}(图片|照片|扫描件)"),
    re.compile(r"(请|需要)上传.{0,12}(图片|照片|扫描件)"),
    re.compile(r"上传.{0,12}(清晰|高质量).{0,8}(图片|照片|扫描件)"),
    re.compile(r"(无法|不能|未能)识别(图片|图像|文档|内容|文字)?"),
    re.compile(r"识别失败|无法提取|提取失败|无法读取"),
    re.compile(r"(没有|未)检测到.{0,8}(任何)?文字"),
    re.compile(r"(图片|图像|扫描件).{0,8}(太|不够|比较)?(模糊|不清晰|模糊不清)"),
    re.compile(r"please\s+upload.{0,24}(image|photo|scan)", re.IGNORECASE),
    re.compile(r"unable\s+to\s+(recognize|extract|read)", re.IGNORECASE),
    re.compile(r"no\s+text\s+(was\s+)?(found|detected)", re.IGNORECASE),
    re.compile(
        r"(image|scan).{0,16}(too\s+)?(blurry|unclear|illegible)", re.IGNORECASE,
    ),
)


def ocr_refusal(text: str) -> str | None:
    """Return a stable refusal reason for an OCR output, or None when usable."""
    normalized = unicodedata.normalize("NFKC", text or "").strip()
    compact = re.sub(r"\s+", "", normalized)
    if len(compact) < 2:
        return "empty_ocr_text"
    for pattern in _REFUSAL_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return f"ocr_refusal:{match.group(0)[:40]}"
    return None


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _renderer_available() -> bool:
    return _has_module("fitz") or shutil.which("pdftoppm") is not None


def backend_candidates(settings: Settings | None = None) -> dict[str, dict[str, Any]]:
    """Availability metadata for every optional backend (no side effects)."""
    cfg = settings or load_settings()
    remote_configured = bool((cfg.ocr_remote_url or "").strip())
    renderer = _renderer_available()
    paddle = _has_module("paddleocr")
    tesseract_bin = shutil.which("tesseract")
    return {
        "remote": {
            "available": remote_configured,
            "configured": remote_configured,
            "detail": (
                "远程 OCR 服务已配置" if remote_configured
                else "未配置 POLY_OCR_REMOTE_URL"
            ),
        },
        "paddleocr": {
            "available": bool(paddle and renderer),
            "installed": paddle,
            "renderer": renderer,
            "detail": (
                "PaddleOCR 可用" if paddle and renderer
                else "缺少 paddleocr 或 PDF 渲染器（pymupdf/pdftoppm）"
            ),
        },
        "tesseract": {
            "available": bool(tesseract_bin and renderer),
            "installed": bool(tesseract_bin),
            "renderer": renderer,
            "detail": (
                "Tesseract 可用" if tesseract_bin and renderer
                else "缺少 tesseract 或 PDF 渲染器（pymupdf/pdftoppm）"
            ),
        },
    }


def _select_backend(
    cfg: Settings, candidates: dict[str, dict[str, Any]],
) -> tuple[str | None, str]:
    configured = (cfg.ocr_backend or "auto").strip().lower()
    if configured in ("none", "off", "disabled"):
        return None, "OCR 已关闭（POLY_OCR_BACKEND=none）"
    if configured == "remote":
        if candidates["remote"]["available"]:
            return "remote", ""
        return None, "POLY_OCR_BACKEND=remote 但未配置 POLY_OCR_REMOTE_URL"
    if configured in ("paddleocr", "tesseract"):
        if candidates[configured]["available"]:
            return configured, ""
        return None, f"{configured} 后端不可用：{candidates[configured]['detail']}"
    for name in _BACKENDS:
        if candidates[name]["available"]:
            return name, ""
    return None, "未配置远程 OCR，且本机没有可用的 PaddleOCR/Tesseract 与 PDF 渲染器"


def backend_status(settings: Settings | None = None) -> dict[str, Any]:
    """Report the selected OCR backend and availability for capabilities."""
    cfg = settings or load_settings()
    candidates = backend_candidates(cfg)
    selected, detail = _select_backend(cfg, candidates)
    return {
        "configured": (cfg.ocr_backend or "auto").strip().lower(),
        "backend": selected or "none",
        "selected": selected,
        "available": selected is not None,
        "detail": detail or f"使用 {selected} OCR 后端",
        "maxPages": int(cfg.ocr_max_pages),
        "remoteConfigured": bool((cfg.ocr_remote_url or "").strip()),
        "candidates": {
            name: bool(meta.get("available")) for name, meta in candidates.items()
        },
    }


def _extract_remote_text(payload: Any) -> str:
    """Accept the common OCR response shapes without assuming one vendor."""
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, (int, float)):
        return str(payload)
    if isinstance(payload, list):
        parts = [_extract_remote_text(item) for item in payload]
        return "\n".join(part for part in parts if part.strip())
    if isinstance(payload, dict):
        chunks: list[str] = []
        for key in ("text", "content", "ocrText", "result", "pages", "data", "output"):
            if key in payload:
                value = _extract_remote_text(payload[key])
                if value.strip():
                    chunks.append(value)
        return "\n".join(chunks)
    return ""


def _remote_ocr(raw: bytes, filename: str, cfg: Settings) -> str:
    url = (cfg.ocr_remote_url or "").strip()
    if not url:
        raise OcrFailed("remote", "POLY_OCR_REMOTE_URL is empty")
    payload = {
        "filename": filename,
        "mime": "application/pdf",
        "contentBase64": base64.b64encode(raw).decode("ascii"),
    }
    headers = {"Content-Type": "application/json"}
    if cfg.ocr_remote_api_key:
        headers["Authorization"] = f"Bearer {cfg.ocr_remote_api_key}"
    dev = app_config.is_dev_env(cfg.env)
    try:
        response = egress.pinned_http_request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=float(cfg.ocr_remote_timeout_seconds),
            field="ocrRemoteUrl",
            max_bytes=4 * 1024 * 1024,
            dev=dev,
            allow_private=dev,
        )
    except AppError as exc:
        raise OcrFailed("remote", f"{exc.normalized_code()}: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - report backend failure honestly
        raise OcrFailed("remote", f"{type(exc).__name__}: {exc}") from exc
    text = response.body.decode("utf-8", errors="replace")
    if response.status < 200 or response.status >= 300:
        raise OcrFailed("remote", f"HTTP {response.status}: {text[:200]}")
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = text
    return _extract_remote_text(parsed)


def _render_pdf_pages(raw: bytes, max_pages: int) -> list[bytes]:
    """Render PDF pages to PNG bytes via PyMuPDF or pdftoppm."""
    limit = max(1, int(max_pages))
    if _has_module("fitz"):
        import fitz  # type: ignore[import-not-found]

        doc = fitz.open(stream=raw, filetype="pdf")
        try:
            pages: list[bytes] = []
            for index in range(min(len(doc), limit)):
                page = doc.load_page(index)
                pix = page.get_pixmap(dpi=200)
                pages.append(bytes(pix.tobytes("png")))
            return pages
        finally:
            doc.close()
    binary = shutil.which("pdftoppm")
    if not binary:
        raise OcrFailed("local", "PDF 渲染器不可用（需要 pymupdf 或 pdftoppm）")
    with tempfile.TemporaryDirectory(prefix="poly-ocr-") as tmp:
        source = Path(tmp) / "source.pdf"
        source.write_bytes(raw)
        command = [
            binary, "-png", "-r", "200", "-f", "1", "-l", str(limit),
            str(source), str(Path(tmp) / "page"),
        ]
        try:
            completed = subprocess.run(
                command, capture_output=True, timeout=60, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise OcrFailed("local", f"pdftoppm 执行失败: {exc}") from exc
        if completed.returncode != 0:
            raise OcrFailed(
                "local", completed.stderr.decode("utf-8", errors="replace")[:200],
            )
        images = sorted(Path(tmp).glob("page-*.png"))
        return [path.read_bytes() for path in images[:limit]]


def _collect_paddle_text(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, dict):
        out: list[str] = []
        for key in ("rec_texts", "text", "texts"):
            if key in value:
                out.extend(_collect_paddle_text(value[key]))
        return out
    if isinstance(value, (list, tuple)):
        if (
            len(value) == 2
            and isinstance(value[0], str)
            and isinstance(value[1], (int, float))
        ):
            return [value[0]]
        out = []
        for item in value:
            out.extend(_collect_paddle_text(item))
        return out
    return []


def _paddleocr_text(raw: bytes, cfg: Settings) -> str:
    try:
        from paddleocr import PaddleOCR  # type: ignore[import-not-found]
    except Exception as exc:  # noqa: BLE001
        raise OcrFailed("paddleocr", f"PaddleOCR 导入失败: {exc}") from exc
    images = _render_pdf_pages(raw, cfg.ocr_max_pages)
    if not images:
        return ""
    with tempfile.TemporaryDirectory(prefix="poly-paddle-") as tmp:
        try:
            try:
                engine = PaddleOCR(use_angle_cls=True, lang="ch", show_log=False)
            except TypeError:
                engine = PaddleOCR(use_angle_cls=True, lang="ch")
        except Exception as exc:  # noqa: BLE001
            raise OcrFailed("paddleocr", f"PaddleOCR 初始化失败: {exc}") from exc
        parts: list[str] = []
        for index, image in enumerate(images):
            path = Path(tmp) / f"page-{index}.png"
            path.write_bytes(image)
            try:
                try:
                    result = engine.ocr(str(path), cls=True)
                except TypeError:
                    result = engine.ocr(str(path))
            except Exception as exc:  # noqa: BLE001
                raise OcrFailed("paddleocr", f"PaddleOCR 识别失败: {exc}") from exc
            parts.extend(_collect_paddle_text(result))
        return "\n".join(part.strip() for part in parts if part.strip())


def _tesseract_text(raw: bytes, cfg: Settings) -> str:
    binary = shutil.which("tesseract")
    if not binary:
        raise OcrFailed("tesseract", "tesseract 未安装")
    images = _render_pdf_pages(raw, cfg.ocr_max_pages)
    if not images:
        return ""
    language = (cfg.ocr_languages or "eng").strip()
    timeout = float(cfg.ocr_remote_timeout_seconds)
    parts: list[str] = []
    with tempfile.TemporaryDirectory(prefix="poly-tess-") as tmp:
        for index, image in enumerate(images):
            path = Path(tmp) / f"page-{index}.png"
            path.write_bytes(image)
            text = _run_tesseract(binary, path, language, timeout)
            if text.strip():
                parts.append(text.strip())
    return "\n".join(parts)


def _run_tesseract(
    binary: str, path: Path, language: str, timeout: float,
) -> str:
    for lang in (language, "eng"):
        try:
            completed = subprocess.run(
                [binary, str(path), "stdout", "-l", lang],
                capture_output=True, timeout=timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            if lang == "eng":
                raise OcrFailed("tesseract", f"tesseract 执行失败: {exc}") from exc
            continue
        if completed.returncode == 0:
            return completed.stdout.decode("utf-8", errors="replace")
        if lang == "eng":
            detail = completed.stderr.decode("utf-8", errors="replace")[:200]
            raise OcrFailed("tesseract", f"tesseract 失败: {detail}")
    return ""


def extract_pdf_ocr(
    raw: bytes,
    filename: str,
    *,
    settings: Settings | None = None,
) -> tuple[str, str]:
    """Run OCR for a scanned PDF; returns ``(text, backend_name)``.

    Raises ``OcrUnavailable`` when no backend is configured/installed,
    ``OcrRefused`` when the output looks like a refusal/empty result, and
    ``OcrFailed`` when the chosen backend errored.
    """
    cfg = settings or load_settings()
    candidates = backend_candidates(cfg)
    selected, detail = _select_backend(cfg, candidates)
    if selected is None:
        raise OcrUnavailable(detail)

    explicit = (cfg.ocr_backend or "auto").strip().lower() in _BACKENDS
    order = [selected] if explicit else [
        name for name in _BACKENDS if candidates[name]["available"]
    ]
    errors: list[str] = []
    for backend in order:
        try:
            if backend == "remote":
                text = _remote_ocr(raw, filename, cfg)
            elif backend == "paddleocr":
                text = _paddleocr_text(raw, cfg)
            else:
                text = _tesseract_text(raw, cfg)
        except OcrFailed as exc:
            errors.append(f"{exc.backend}: {exc.detail}")
            continue
        refusal = ocr_refusal(text)
        if refusal is not None:
            raise OcrRefused(refusal, refusal, backend=backend)
        if text.strip():
            return text.strip(), backend
        errors.append(f"{backend}: 未返回文本")
    raise OcrFailed(selected, "; ".join(errors[:3]))


__all__ = [
    "OcrFailed",
    "OcrRefused",
    "OcrUnavailable",
    "backend_candidates",
    "backend_status",
    "extract_pdf_ocr",
    "ocr_refusal",
]
