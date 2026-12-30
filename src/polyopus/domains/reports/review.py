"""P1-09: field-path helpers for report review and conflict resolution."""

from __future__ import annotations

import copy
from typing import Any

from polyopus.domains.reports import extractor
from polyopus.platform.errors import AppError

ACTIONS = ("accept", "not_applicable", "correct", "resolve_conflict")


def _escape(value: object) -> str:
    return str(value).replace("~", "~0").replace("/", "~1")


def _unescape(value: str) -> str:
    return value.replace("~1", "/").replace("~0", "~")


def pointer_for(*parts: object) -> str:
    return "/" + "/".join(_escape(part) for part in parts)


def resolve_field(result: dict[str, Any], field_key: str) -> dict[str, Any]:
    key = str(field_key or "")
    if not key.startswith("/"):
        raise AppError(
            "VALIDATION_FAILED", details={"field": "fieldKey"},
        )
    current: Any = result
    for raw in key.lstrip("/").split("/"):
        token = _unescape(raw)
        if isinstance(current, list):
            try:
                index = int(token)
            except ValueError as exc:
                raise AppError(
                    "VALIDATION_FAILED", details={"field": "fieldKey"},
                ) from exc
            if index < 0 or index >= len(current):
                raise AppError(
                    "NOT_FOUND", details={"fieldKey": key},
                )
            current = current[index]
        elif isinstance(current, dict):
            if token not in current:
                raise AppError(
                    "NOT_FOUND", details={"fieldKey": key},
                )
            current = current[token]
        else:
            raise AppError("NOT_FOUND", details={"fieldKey": key})
    if not isinstance(current, dict) or not (
        "字段名" in current or "value_raw" in current
    ):
        raise AppError("NOT_FOUND", details={"fieldKey": key})
    return current


def list_fields(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Return reviewable fields with stable JSON Pointer keys."""
    out: list[dict[str, Any]] = []

    def visit_group(
        group: dict[str, Any], prefix: tuple[object, ...], code: str,
    ) -> None:
        title = str(group.get("分组") or "其他")
        for index, field in enumerate(group.get("字段") or []):
            if not isinstance(field, dict):
                continue
            key = pointer_for(*prefix, "字段", index)
            out.append({
                "fieldKey": key,
                "fieldName": str(field.get("字段名") or ""),
                "group": title,
                "categoryCode": code,
                "objectIndex": None,
                "value": field.get("值"),
                "valueNormalized": field.get("value_normalized"),
                "value_raw": field.get("value_raw") or field.get("值"),
                "value_normalized": field.get("value_normalized"),
                "unit": field.get("单位") or field.get("unit"),
                "status": field.get("status") or field.get("校验状态"),
                "confidence": field.get("confidence"),
                "pages": field.get("依据页码") or field.get("pages") or [],
                "quote": field.get("依据原文") or field.get("quote") or "",
                "bbox": field.get("bbox"),
                "anchor": field.get("anchor"),
                "conflict": bool(field.get("存在冲突")),
                "conflicts": field.get("冲突") or [],
                "reviewedBy": field.get("reviewedBy"),
                "reviewedAt": field.get("reviewedAt"),
                "reviewNote": field.get("reviewNote") or "",
            })
        for obj_index, obj in enumerate(group.get("对象") or []):
            if not isinstance(obj, dict):
                continue
            for index, field in enumerate(obj.get("字段") or []):
                if not isinstance(field, dict):
                    continue
                key = pointer_for(
                    *prefix, "对象", obj_index, "字段", index,
                )
                out.append({
                    "fieldKey": key,
                    "fieldName": str(field.get("字段名") or ""),
                    "group": title,
                    "categoryCode": code,
                    "objectIndex": obj_index,
                    "value": field.get("值"),
                    "valueNormalized": field.get("value_normalized"),
                    "value_raw": field.get("value_raw") or field.get("值"),
                    "value_normalized": field.get("value_normalized"),
                    "unit": field.get("单位") or field.get("unit"),
                    "status": field.get("status") or field.get("校验状态"),
                    "confidence": field.get("confidence"),
                    "pages": field.get("依据页码") or field.get("pages") or [],
                    "quote": field.get("依据原文") or field.get("quote") or "",
                    "bbox": field.get("bbox"),
                    "anchor": field.get("anchor"),
                    "conflict": bool(field.get("存在冲突")),
                    "conflicts": field.get("冲突") or [],
                    "reviewedBy": field.get("reviewedBy"),
                    "reviewedAt": field.get("reviewedAt"),
                    "reviewNote": field.get("reviewNote") or "",
                })

    for index, group in enumerate(result.get("报告公共信息") or []):
        if isinstance(group, dict):
            visit_group(group, ("报告公共信息", index), "")
    content = result.get("大类内容")
    if isinstance(content, dict):
        for code, groups in content.items():
            for index, group in enumerate(groups or []):
                if isinstance(group, dict):
                    visit_group(
                        group, ("大类内容", code, index), str(code),
                    )
    return out


def apply_action(
    field: dict[str, Any],
    *,
    action: str,
    value: str | None,
    actor_id: str,
    note: str,
    now: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if action not in ACTIONS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "action", "allowed": list(ACTIONS)},
        )
    before = copy.deepcopy(field)
    unit = str(field.get("单位") or field.get("unit") or "") or None
    if action in ("correct", "resolve_conflict"):
        clean = str(value or "").strip()
        if not clean:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "value", "reason": "required"},
            )
        field.setdefault("原值", field.get("值"))
        field["值"] = clean
        field["value_raw"] = clean
        field["value_normalized"] = extractor._normalize_value(clean, unit)
    if action == "accept":
        field["校验状态"] = "accepted"
        field["status"] = "accepted"
    elif action == "not_applicable":
        field["校验状态"] = "not_applicable"
        field["status"] = "not_applicable"
        field["不适用"] = True
    elif action == "correct":
        field["校验状态"] = "corrected"
        field["status"] = "corrected"
        field["人工修正"] = True
    else:
        field["校验状态"] = "verified"
        field["status"] = "verified"
        field["存在冲突"] = False
        field["冲突已解决"] = True
        field["解决值"] = str(field.get("值") or "")
    field["reviewedBy"] = actor_id
    field["reviewedAt"] = int(now)
    field["reviewNote"] = str(note or "")
    after = copy.deepcopy(field)
    return before, after


__all__ = [
    "ACTIONS",
    "apply_action",
    "list_fields",
    "pointer_for",
    "resolve_field",
]
