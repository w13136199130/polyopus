"""Token budget estimation and provider-usage calibration (LV2-03).

Characters-per-token heuristics from the optimization plan:

- CJK characters: 1.6 chars / token
- JSON payloads: 3.0 chars / token
- Latin/other text: 4.0 chars / token

The estimator is still a guard rail (not billing), but provider ``usage``
reports feed a small per-tenant/model calibration factor so systematic
over/underestimation is corrected over time.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from typing import Any

from polyopus.kernel.models.gateway import ChatMessage, ModelCaps
from polyopus.platform.db.tx import transaction

CJK_CHARS_PER_TOKEN = 1.6
JSON_CHARS_PER_TOKEN = 3.0
LATIN_CHARS_PER_TOKEN = 4.0
MESSAGE_OVERHEAD_TOKENS = 8
MIN_BUDGET_TOKENS = 512
DEFAULT_OUTPUT_RESERVE = 2_048
CALIBRATION_MIN = 0.5
CALIBRATION_MAX = 2.0
CALIBRATION_MAX_SAMPLES = 50

_CJK_RANGES = (
    (0x2E80, 0x2FFF),  # radicals / punctuation
    (0x3000, 0x303F),  # CJK symbols and punctuation
    (0x3040, 0x30FF),  # kana
    (0x3400, 0x4DBF),  # CJK extension A
    (0x4E00, 0x9FFF),  # CJK unified ideographs
    (0xAC00, 0xD7AF),  # Hangul
    (0xF900, 0xFAFF),  # CJK compatibility
    (0xFF00, 0xFFEF),  # full-width forms
)


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(start <= code <= end for start, end in _CJK_RANGES)


def _looks_like_json(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return False
    return isinstance(parsed, (dict, list))


def estimate_text_tokens(
    text: str, *, calibration: float = 1.0,
) -> int:
    """Estimate tokens for one text blob without calibration."""
    if not text:
        return 0
    if _looks_like_json(text):
        raw = max(1, int(math.ceil(len(text) / JSON_CHARS_PER_TOKEN)))
    else:
        cjk = sum(1 for char in text if _is_cjk(char))
        other = len(text) - cjk
        raw = max(
            1,
            int(
                math.ceil(
                    cjk / CJK_CHARS_PER_TOKEN
                    + other / LATIN_CHARS_PER_TOKEN
                )
            ),
        )
    factor = min(CALIBRATION_MAX, max(CALIBRATION_MIN, float(calibration)))
    return max(1, int(math.ceil(raw * factor)))


def estimate_tokens(text: str, *, calibration: float = 1.0) -> int:
    """Public estimator used by context assembly (calibration optional)."""
    return estimate_text_tokens(text, calibration=calibration)


def estimate_message_tokens(
    content: str, *, calibration: float = 1.0,
) -> int:
    return estimate_text_tokens(content, calibration=calibration) + (
        MESSAGE_OVERHEAD_TOKENS
    )


def estimate_messages_tokens(
    messages: list[ChatMessage] | tuple[ChatMessage, ...],
    *,
    calibration: float = 1.0,
) -> int:
    return sum(
        estimate_message_tokens(message.content, calibration=calibration)
        + 256 * len(getattr(message, "images", ()) or ())
        for message in messages
    )


def tool_specs_payload(tools: Any) -> list[dict[str, object]]:
    """Provider-shaped tool-schema payload used for budget and manifests."""
    payload: list[dict[str, object]] = []
    for tool in tools or ():
        name = str(getattr(tool, "name", "") or "")
        if not name:
            continue
        payload.append({
            "type": "function",
            "function": {
                "name": name.replace(".", "_"),
                "description": str(getattr(tool, "description", "") or ""),
                "parameters": (
                    getattr(tool, "parameters_json_schema", None) or {}
                ),
            },
        })
    return payload


def estimate_tool_specs_tokens(tools: Any) -> int:
    """Estimate the provider tool-schema payload actually sent for a request."""
    payload = tool_specs_payload(tools)
    if not payload:
        return 0
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), default=str,
    )
    return estimate_text_tokens(encoded)


def context_window(caps: ModelCaps | Any) -> int:
    raw = getattr(caps, "max_input_tokens", None)
    try:
        value = int(raw) if raw is not None else 32_000
    except (TypeError, ValueError):
        value = 32_000
    return max(MIN_BUDGET_TOKENS, value)


def output_reserve(caps: ModelCaps | Any) -> int:
    window = context_window(caps)
    raw = getattr(caps, "max_output_tokens", None)
    try:
        requested = int(raw) if raw is not None else DEFAULT_OUTPUT_RESERVE
    except (TypeError, ValueError):
        requested = DEFAULT_OUTPUT_RESERVE
    requested = max(MIN_BUDGET_TOKENS, requested)
    return min(requested, max(MIN_BUDGET_TOKENS, window // 4))


def request_output_budget(
    caps: ModelCaps | Any,
    *,
    input_tokens: int | None = None,
    requested: int | None = None,
) -> int:
    """Output limit for one request: caps, optional caller request, remaining room."""
    planned = output_reserve(caps)
    if requested is not None and int(requested) > 0:
        planned = min(planned, max(MIN_BUDGET_TOKENS, int(requested)))
    if input_tokens is not None:
        available = context_window(caps) - max(0, int(input_tokens))
        planned = min(planned, max(MIN_BUDGET_TOKENS, available))
    return max(MIN_BUDGET_TOKENS, planned)


def input_budget(caps: ModelCaps | Any) -> int:
    window = context_window(caps)
    return max(MIN_BUDGET_TOKENS, window - output_reserve(caps))


def _clamp_ratio(value: float) -> float:
    return min(CALIBRATION_MAX, max(CALIBRATION_MIN, value))


def calibration_ratio(
    conn: sqlite3.Connection, *, tenant_id: str, model: str,
) -> float:
    if not model:
        return 1.0
    try:
        row = conn.execute(
            "SELECT ratio FROM context_calibrations"
            " WHERE tenant_id = ? AND model = ?",
            (tenant_id, model),
        ).fetchone()
    except sqlite3.Error:
        return 1.0
    if row is None or row[0] is None:
        return 1.0
    try:
        return _clamp_ratio(float(row[0]))
    except (TypeError, ValueError):
        return 1.0


def record_usage_calibration(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    model: str,
    estimated_tokens: int,
    actual_tokens: int,
) -> float:
    """Update EWMA calibration factor from provider usage; returns factor."""
    current = calibration_ratio(conn, tenant_id=tenant_id, model=model)
    if (
        not model
        or estimated_tokens <= 0
        or actual_tokens <= 0
    ):
        return current
    observed = _clamp_ratio(actual_tokens / float(estimated_tokens))
    now = int(time.time())
    try:
        with transaction(conn):
            row = conn.execute(
                "SELECT ratio, samples FROM context_calibrations"
                " WHERE tenant_id = ? AND model = ?",
                (tenant_id, model),
            ).fetchone()
            old_ratio = (
                _clamp_ratio(float(row["ratio"]))
                if row is not None and row["ratio"] is not None else current
            )
            old_samples = (
                max(0, int(row["samples"] or 0)) if row is not None else 0
            )
            samples = min(CALIBRATION_MAX_SAMPLES, old_samples + 1)
            if old_samples == 0:
                next_ratio = observed
            else:
                next_ratio = old_ratio + (observed - old_ratio) / samples
            next_ratio = _clamp_ratio(next_ratio)
            conn.execute(
                "INSERT INTO context_calibrations"
                " (tenant_id, model, ratio, samples, updated_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(tenant_id, model) DO UPDATE SET"
                " ratio = excluded.ratio, samples = excluded.samples,"
                " updated_at = excluded.updated_at",
                (tenant_id, model, next_ratio, samples, now),
            )
        return next_ratio
    except sqlite3.Error:
        return current


__all__ = [
    "CJK_CHARS_PER_TOKEN",
    "DEFAULT_OUTPUT_RESERVE",
    "JSON_CHARS_PER_TOKEN",
    "LATIN_CHARS_PER_TOKEN",
    "MESSAGE_OVERHEAD_TOKENS",
    "MIN_BUDGET_TOKENS",
    "calibration_ratio",
    "context_window",
    "estimate_message_tokens",
    "estimate_messages_tokens",
    "estimate_tool_specs_tokens",
    "tool_specs_payload",
    "estimate_text_tokens",
    "estimate_tokens",
    "input_budget",
    "output_reserve",
    "record_usage_calibration",
    "request_output_budget",
]
