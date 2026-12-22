"""PII detection and masking utilities (LV3-04).

Patterns cover common Chinese/international PII (email, CN mobile, 18-digit
resident id, bank card). ``mask_pii`` keeps a small prefix/suffix for support
workflows while removing the identifying payload; ``detect_pii`` reports only
types (never values) for audit/export manifests.
"""

from __future__ import annotations

import re
from typing import Any

EMAIL_RE = re.compile(r"(?i)\b([A-Z0-9._%+-])[A-Z0-9._%+-]*@([A-Z0-9.-]+\.[A-Z]{2,})\b")
PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
CN_ID_RE = re.compile(
    r"(?<!\d)([1-9]\d{2})\d{11}(\d{3}[0-9Xx])(?!\d)"
)
BANK_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")

PII_FIELD_KEYS = frozenset({
    "email", "email_address", "phone", "phone_number", "mobile", "cellphone",
    "id_card", "id_number", "idcard", "identity_no", "bank_card", "card_no",
})


def _email(match: re.Match[str]) -> str:
    return f"{match.group(1)}***@{match.group(2)}"


def _phone(match: re.Match[str]) -> str:
    return f"{match.group(1)}****{match.group(2)}"


def _cn_id(match: re.Match[str]) -> str:
    return f"{match.group(1)}***********{match.group(2)}"


def _bank_card(match: re.Match[str]) -> str:
    return f"{match.group(1)}********{match.group(2)}"


def mask_pii(text: str) -> str:
    """Mask recognised PII values in a string; non-PII text is unchanged."""
    if not text:
        return text
    out = EMAIL_RE.sub(_email, text)
    out = CN_ID_RE.sub(_cn_id, out)
    out = BANK_CARD_RE.sub(_bank_card, out)
    out = PHONE_RE.sub(_phone, out)
    return out


def detect_pii(text: str) -> list[str]:
    """Return sorted PII categories present in ``text`` (no values)."""
    found: set[str] = set()
    if EMAIL_RE.search(text):
        found.add("email")
    if PHONE_RE.search(text):
        found.add("phone")
    if CN_ID_RE.search(text):
        found.add("cn_id")
    # Chinese resident ids are 18 digits and also match the bank-card shape.
    scrubbed = CN_ID_RE.sub("", text)
    if BANK_CARD_RE.search(scrubbed):
        found.add("bank_card")
    return sorted(found)


def _key_is_pii(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return normalized in PII_FIELD_KEYS or any(
        normalized.endswith(f"_{suffix}") for suffix in PII_FIELD_KEYS
    )


def redact_pii(value: Any) -> Any:
    """Recursively mask PII field values and recognised PII in strings."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if _key_is_pii(str(key)) and isinstance(item, str):
                out[key] = mask_pii(item) if item else item
            else:
                out[key] = redact_pii(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_pii(item) for item in value]
    if isinstance(value, str):
        return mask_pii(value)
    return value


def summarize_pii(value: Any) -> dict[str, int]:
    """Count detected PII categories in a JSON-like structure (no values)."""
    counts: dict[str, int] = {}

    def walk(item: Any, key: str = "") -> None:
        if isinstance(item, dict):
            for child_key, child in item.items():
                walk(child, str(child_key))
        elif isinstance(item, (list, tuple)):
            for child in item:
                walk(child, key)
        elif isinstance(item, str):
            if _key_is_pii(key) and item:
                counts["field"] = counts.get("field", 0) + 1
            for category in detect_pii(item):
                counts[category] = counts.get(category, 0) + 1

    walk(value)
    return dict(sorted(counts.items()))


__all__ = [
    "PII_FIELD_KEYS",
    "detect_pii",
    "mask_pii",
    "redact_pii",
    "summarize_pii",
]
