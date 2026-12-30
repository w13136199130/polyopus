"""P1-09: strict JSON Schema for group-level report extraction responses."""

from __future__ import annotations

from typing import Any

_SCALAR = ["string", "number", "boolean", "null"]

FIELD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["字段名"],
    "properties": {
        "字段名": {"type": "string", "minLength": 1},
        "值": {"type": _SCALAR},
        "单位": {"type": ["string", "null"]},
        "依据页码": {
            "type": "array",
            "items": {"type": "integer"},
        },
        "依据原文": {"type": "string"},
    },
}

OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["字段"],
    "properties": {
        "字段": {"type": "array", "items": FIELD_SCHEMA},
    },
}

GROUP_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["分组"],
    "properties": {
        "分组": {"type": "string"},
        "字段": {"type": "array", "items": FIELD_SCHEMA},
        "对象": {"type": "array", "items": OBJECT_SCHEMA},
    },
    "anyOf": [
        {"required": ["字段"]},
        {"required": ["对象"]},
    ],
}


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False


def _validate(
    value: Any, schema: dict[str, Any], path: str, errors: list[str],
) -> None:
    expected = schema.get("type")
    if isinstance(expected, str):
        if not _type_ok(value, expected):
            errors.append(f"{path}: expected {expected}")
            return
    elif isinstance(expected, list):
        if not any(_type_ok(value, item) for item in expected):
            errors.append(f"{path}: expected one of {expected}")
            return
    if "anyOf" in schema:
        alternatives = schema["anyOf"]
        if not any(
            not _sub_errors(value, option, path)
            for option in alternatives if isinstance(option, dict)
        ):
            errors.append(f"{path}: no anyOf branch matched")
    if isinstance(value, str):
        min_length = schema.get("minLength")
        if isinstance(min_length, int) and len(value) < min_length:
            errors.append(f"{path}: shorter than {min_length}")
    if isinstance(value, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                _validate(item, item_schema, f"{path}[{index}]", errors)
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}.{key}: required")
        properties = schema.get("properties") or {}
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    errors.append(f"{path}.{key}: additional property")
        if isinstance(properties, dict):
            for key, sub_schema in properties.items():
                if key in value and isinstance(sub_schema, dict):
                    _validate(value[key], sub_schema, f"{path}.{key}", errors)


def _sub_errors(
    value: Any, schema: dict[str, Any], path: str,
) -> list[str]:
    errors: list[str] = []
    _validate(value, schema, path, errors)
    return errors


def validate_group_response(payload: Any) -> tuple[str, ...]:
    errors: list[str] = []
    _validate(payload, GROUP_RESPONSE_SCHEMA, "$", errors)
    return tuple(errors)


__all__ = [
    "FIELD_SCHEMA",
    "GROUP_RESPONSE_SCHEMA",
    "OBJECT_SCHEMA",
    "validate_group_response",
]
