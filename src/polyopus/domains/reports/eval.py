"""P1-09: offline evaluation for saved flood-impact extraction results.

Golden cases contain the expected fields/categories/objects and point at
saved extractor result JSON files (``results/<case-id>.json``).  The scorer
reports field precision/recall/F1, evidence support, page-localization
accuracy, category macro F1, object F1, abstention/miss rate, and aggregate
usage when the saved results include a ``usage`` object.

The repository ships only a synthetic smoke fixture.  Acceptance for P1-09
requires a separately curated set of 30-50 de-identified real reports.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

USABLE_EVIDENCE = {"verified", "accepted", "corrected", "resolved"}


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _group_entries(
    group: dict[str, Any], category: str,
) -> list[dict[str, Any]]:
    title = _text(group.get("分组") or group.get("标题"))
    out: list[dict[str, Any]] = []
    for field in group.get("字段") or []:
        if isinstance(field, dict):
            out.append(_field_entry(field, title, category, {}))
    for obj in group.get("对象") or []:
        if not isinstance(obj, dict):
            continue
        fields: list[dict[str, Any]] = []
        obj_map: dict[str, str] = {}
        for field in obj.get("字段") or []:
            if isinstance(field, dict):
                fields.append(field)
                obj_map[_text(field.get("字段名"))] = _text(field.get("值"))
        for field in fields:
            out.append(_field_entry(field, title, category, obj_map))
    return out


def _field_entry(
    field: dict[str, Any], group: str, category: str,
    objects: dict[str, str],
) -> dict[str, Any]:
    return {
        "group": group,
        "category": category,
        "name": _text(field.get("字段名") or field.get("name")),
        "value": _text(field.get("值") if "值" in field else field.get("value")),
        "unit": _text(field.get("单位") if "单位" in field else field.get("unit")),
        "pages": list(field.get("依据页码") or field.get("pages") or []),
        "quote": _text(field.get("依据原文") or field.get("quote")),
        "status": _text(field.get("status") or field.get("校验状态")),
        "object": objects,
    }


def extract_fields(result: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for group in result.get("报告公共信息") or []:
        if isinstance(group, dict):
            out.extend(_group_entries(group, ""))
    content = result.get("大类内容")
    if isinstance(content, dict):
        for code, groups in content.items():
            for group in groups or []:
                if isinstance(group, dict):
                    out.extend(_group_entries(group, str(code)))
    return out


def extract_objects(result: dict[str, Any]) -> list[dict[str, Any]]:
    groups: list[tuple[str, dict[str, Any]]] = []
    for group in result.get("报告公共信息") or []:
        if isinstance(group, dict):
            groups.append(("", group))
    content = result.get("大类内容")
    if isinstance(content, dict):
        for code, rows in content.items():
            for group in rows or []:
                if isinstance(group, dict):
                    groups.append((str(code), group))
    out: list[dict[str, Any]] = []
    for code, group in groups:
        title = _text(group.get("分组") or group.get("标题"))
        for obj in group.get("对象") or []:
            if not isinstance(obj, dict):
                continue
            keys: dict[str, str] = {}
            for field in obj.get("字段") or []:
                if isinstance(field, dict):
                    keys[_text(field.get("字段名"))] = _text(field.get("值"))
            out.append({"category": code, "group": title, "keys": keys})
    return out


def extract_categories(result: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for item in result.get("工程大类") or []:
        if isinstance(item, dict):
            code = _text(item.get("编码") or item.get("code"))
            if code:
                out.add(code)
    return out


def _expected_field_key(entry: dict[str, Any]) -> tuple[str, str, str]:
    expected_object = entry.get("object") or {}
    obj = "&".join(
        f"{key}={_text(value)}"
        for key, value in sorted(expected_object.items())
    )
    return (
        _text(entry.get("group")),
        _text(entry.get("name")),
        obj,
    )


def _match_expected_field(
    expected: dict[str, Any], predicted: dict[str, Any],
) -> bool:
    if _text(expected.get("group")) != predicted["group"]:
        return False
    if _text(expected.get("name")) != predicted["name"]:
        return False
    if _text(expected.get("value")) != predicted["value"]:
        return False
    if _text(expected.get("unit")) and _text(expected.get("unit")) != predicted["unit"]:
        return False
    expected_object = expected.get("object") or {}
    return all(
        predicted["object"].get(_text(key)) == _text(value)
        for key, value in expected_object.items()
    )


def _object_matches(expected: dict[str, Any], predicted: dict[str, Any]) -> bool:
    if _text(expected.get("group")) and (
        _text(expected.get("group")) != predicted["group"]
    ):
        return False
    expected_keys = expected.get("keys") or {}
    return all(
        predicted["keys"].get(_text(key)) == _text(value)
        for key, value in expected_keys.items()
    )


def _f1(tp: int, fp: int, fn: int) -> float:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return (
        2 * precision * recall / (precision + recall)
        if precision + recall else 0.0
    )


def evaluate(
    cases: list[dict[str, Any]],
    results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Score saved result JSON by case id; missing results count as misses."""
    field_tp = field_predicted = field_expected = 0
    pages_expected = pages_correct = 0
    evidence_supported = 0
    object_tp = object_predicted = object_expected = 0
    category_tp = category_fp = category_fn = 0
    category_labels: set[str] = set()
    usage = {"calls": 0, "tokens": 0, "costMicros": 0}
    per_case: list[dict[str, Any]] = []

    for case in cases:
        case_id = _text(case.get("id"))
        result = results.get(case_id) or {}
        expected_fields = [
            item for item in case.get("fields") or [] if isinstance(item, dict)
        ]
        predicted_fields = extract_fields(result)
        used: set[int] = set()
        matched: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for expected in expected_fields:
            for index, predicted in enumerate(predicted_fields):
                if index in used:
                    continue
                if _match_expected_field(expected, predicted):
                    used.add(index)
                    matched.append((expected, predicted))
                    break
        field_tp += len(matched)
        field_expected += len(expected_fields)
        field_predicted += len(predicted_fields)
        for expected, predicted in matched:
            if (
                predicted["status"] in USABLE_EVIDENCE
                and (predicted["quote"] or predicted["pages"])
            ):
                evidence_supported += 1
            expected_pages = {int(page) for page in expected.get("pages") or []}
            if expected_pages:
                pages_expected += 1
                if expected_pages & {
                    int(page) for page in predicted["pages"]
                    if isinstance(page, int)
                }:
                    pages_correct += 1

        expected_objects = [
            item for item in case.get("objects") or [] if isinstance(item, dict)
        ]
        predicted_objects = extract_objects(result)
        used_objects: set[int] = set()
        object_hits = 0
        for expected in expected_objects:
            for index, predicted in enumerate(predicted_objects):
                if index in used_objects:
                    continue
                if _object_matches(expected, predicted):
                    used_objects.add(index)
                    object_hits += 1
                    break
        object_tp += object_hits
        object_expected += len(expected_objects)
        object_predicted += len(predicted_objects)

        expected_categories = {
            _text(item) for item in case.get("categories") or [] if _text(item)
        }
        predicted_categories = extract_categories(result)
        category_labels.update(expected_categories | predicted_categories)
        category_tp += len(expected_categories & predicted_categories)
        category_fp += len(predicted_categories - expected_categories)
        category_fn += len(expected_categories - predicted_categories)

        case_usage = result.get("usage")
        if isinstance(case_usage, dict):
            for key in usage:
                usage[key] += int(case_usage.get(key) or 0)
        per_case.append({
            "id": case_id,
            "expectedFields": len(expected_fields),
            "predictedFields": len(predicted_fields),
            "fieldMatches": len(matched),
            "expectedObjects": len(expected_objects),
            "predictedObjects": len(predicted_objects),
            "objectMatches": object_hits,
            "expectedCategories": sorted(expected_categories),
            "predictedCategories": sorted(predicted_categories),
        })

    field_precision = field_tp / field_predicted if field_predicted else 0.0
    field_recall = field_tp / field_expected if field_expected else 0.0
    field_f1 = _f1(field_tp, field_predicted - field_tp, field_expected - field_tp)
    object_precision = object_tp / object_predicted if object_predicted else 0.0
    object_recall = object_tp / object_expected if object_expected else 0.0
    object_f1 = _f1(
        object_tp, object_predicted - object_tp, object_expected - object_tp,
    )
    category_macro = 0.0
    if category_labels:
        f1_values: list[float] = []
        for label in sorted(category_labels):
            tp = fp = fn = 0
            for case in cases:
                case_id = _text(case.get("id"))
                result = results.get(case_id) or {}
                expected_cats = {
                    _text(item) for item in case.get("categories") or []
                    if _text(item)
                }
                predicted_cats = extract_categories(result)
                if label in expected_cats and label in predicted_cats:
                    tp += 1
                elif label in predicted_cats:
                    fp += 1
                elif label in expected_cats:
                    fn += 1
            f1_values.append(_f1(tp, fp, fn))
        category_macro = sum(f1_values) / len(f1_values)

    return {
        "caseCount": len(cases),
        "fieldExpected": field_expected,
        "fieldPredicted": field_predicted,
        "fieldTruePositive": field_tp,
        "fieldPrecision": round(field_precision, 4),
        "fieldRecall": round(field_recall, 4),
        "fieldF1": round(field_f1, 4),
        "evidenceSupportRate": round(
            evidence_supported / field_tp if field_tp else 0.0, 4,
        ),
        "pageLocalizationAccuracy": (
            round(pages_correct / pages_expected, 4)
            if pages_expected else None
        ),
        "categoryMacroF1": round(category_macro, 4),
        "objectPrecision": round(object_precision, 4),
        "objectRecall": round(object_recall, 4),
        "objectF1": round(object_f1, 4),
        "abstentionMissRate": round(
            (field_expected - field_tp) / field_expected
            if field_expected else 0.0,
            4,
        ),
        "usage": usage,
        "cases": per_case,
    }


def load_golden(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        parsed = json.loads(text)
        rows = parsed.get("cases", []) if isinstance(parsed, dict) else parsed
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("golden cases must be a list of objects")
    return rows


def load_results(directory: Path, cases: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for case in cases:
        case_id = _text(case.get("id"))
        path = directory / f"{case_id}.json"
        if not path.is_file():
            continue
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            out[case_id] = parsed
    return out


__all__ = [
    "evaluate",
    "extract_categories",
    "extract_fields",
    "extract_objects",
    "load_golden",
    "load_results",
]
