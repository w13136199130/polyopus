"""Structured flood-impact report extraction over page-aware chunks.

Extraction is deliberately task-oriented instead of one giant JSON request:
1. classify the report into the four engineering categories;
2. extract the public report groups and category groups one small group at a time;
3. route chunks by field/group keywords before calling the model;
4. retry malformed JSON, then split a chunk and retry smaller pieces;
5. run a focused follow-up pass for template fields that are still missing;
6. merge groups/objects, verify page citations and run deterministic risk rules.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation
from typing import Any

from polyopus.domains.reports import parser as report_parser
from polyopus.domains.reports import template as report_template
from polyopus.domains.reports.response_schema import validate_group_response
from polyopus.platform.errors import AppError

ProgressCallback = Callable[[str, float, str], None]
ModelCaller = Callable[[str, str], str]
AsyncCaller = Callable[[str, str], Awaitable[str]]

_CODE_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_DATA_URL = re.compile(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]+")
_PAREN = re.compile(r"[（(][^）)]*[）)]")
_TERM_SPLIT = re.compile(r"[、，,/；;：:\s]+")
_STRIP_PREFIX = (
    "是否同步", "是否设置", "是否考虑", "是否位于", "是否削弱", "是否满足",
    "是否影响", "是否阻断", "是否跨", "是否实现", "是否开展", "是否与", "是否",
    "对", "与",
)
_STRIP_SUFFIX = ("影响", "结论", "情况", "要求", "分析", "计算", "方式", "标准")

# Per-window soft budget.  P1-09 treats this as a split boundary, not a hard
# truncation: matched page blocks are all retained and larger focus contexts
# are extracted in multiple windows and merged.
_FOCUS_CHARS = 14_000
_MAX_FOLLOW_TASKS = 24
PARSER_VERSION = "p109.1"
PROMPT_VERSION = "p109.1"
SCHEMA_VERSION = "p109.1"


def report_cache_key(
    report: report_parser.ParsedReport,
    template: dict[str, Any],
    model: str,
) -> str:
    """P1-09 cache identity: report+parser+template+schema/prompt+model."""
    payload = {
        "sha256": report.sha256,
        "parser": report.parser,
        "parserVersion": PARSER_VERSION,
        "anchorMode": report.anchor_mode,
        "template": template,
        "schemaVersion": SCHEMA_VERSION,
        "promptVersion": PROMPT_VERSION,
        "model": model,
    }
    raw = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _is_fatal_extraction_error(exc: BaseException) -> bool:
    return isinstance(exc, AppError) and exc.code in (
        "QUOTA_EXCEEDED", "EXPERT_ACCESS_DENIED",
        "REPORT_BUDGET_EXCEEDED",
    )


def _report_budget(
    conn: Any, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    if conn is not None and run_id:
        row = conn.execute(
            "SELECT params_json FROM report_extraction_runs"
            " WHERE tenant_id = ? AND run_id = ?",
            (tenant_id, run_id),
        ).fetchone()
        if row is not None:
            try:
                params = json.loads(str(row["params_json"] or "{}"))
            except (TypeError, ValueError):
                params = {}
            if isinstance(params, dict) and isinstance(params.get("budget"), dict):
                return dict(params["budget"])
    from polyopus.config import load_settings

    settings = load_settings()
    return {
        "maxCalls": int(getattr(settings, "report_run_max_calls", 200) or 0),
        "maxTokens": int(
            getattr(settings, "report_run_max_tokens", 1_000_000) or 0
        ),
        "maxCostMicros": int(
            getattr(settings, "report_run_max_cost_micros", 0) or 0
        ),
        "maxSeconds": float(
            getattr(settings, "report_run_max_seconds", 1800.0) or 0
        ),
    }


def _check_report_budget(
    conn: Any, tenant_id: str, run_id: str, budget: dict[str, Any],
) -> None:
    if conn is None or not run_id:
        return
    row = conn.execute(
        "SELECT COUNT(*) AS calls,"
        " COALESCE(SUM(input_tokens + output_tokens), 0) AS tokens,"
        " COALESCE(SUM(cost_micros), 0) AS cost"
        " FROM usage_ledger"
        " WHERE tenant_id = ? AND run_id = ? AND source = 'report'",
        (tenant_id, run_id),
    ).fetchone()
    calls = int(row["calls"] or 0) if row is not None else 0
    tokens = int(row["tokens"] or 0) if row is not None else 0
    cost = int(row["cost"] or 0) if row is not None else 0
    run_row = conn.execute(
        "SELECT created_at FROM report_extraction_runs"
        " WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    elapsed = (
        max(0.0, time.time() - float(run_row["created_at"] or 0))
        if run_row is not None else 0.0
    )
    checks = (
        ("maxCalls", int(budget.get("maxCalls") or 0), calls),
        ("maxTokens", int(budget.get("maxTokens") or 0), tokens),
        ("maxCostMicros", int(budget.get("maxCostMicros") or 0), cost),
    )
    for name, limit, used in checks:
        if limit > 0 and used >= limit:
            raise AppError(
                "REPORT_BUDGET_EXCEEDED",
                details={
                    "runId": run_id, "reason": name,
                    "limit": limit, "used": used,
                },
            )
    max_seconds = float(budget.get("maxSeconds") or 0)
    if max_seconds > 0 and elapsed >= max_seconds:
        raise AppError(
            "REPORT_BUDGET_EXCEEDED",
            details={
                "runId": run_id, "reason": "maxSeconds",
                "limit": max_seconds, "used": round(elapsed, 2),
            },
        )


def _cached_result(
    conn: Any, tenant_id: str, run_id: str, cache_key: str,
) -> dict[str, Any] | None:
    if conn is None or not run_id or not cache_key:
        return None
    row = conn.execute(
        "SELECT result_json FROM report_extraction_runs"
        " WHERE tenant_id = ? AND cache_key = ?"
        " AND status IN ('done', 'partial') AND result_json <> ''"
        " AND run_id <> ? ORDER BY id DESC LIMIT 1",
        (tenant_id, cache_key, run_id),
    ).fetchone()
    if row is None:
        return None
    try:
        result = json.loads(str(row["result_json"]))
    except (TypeError, ValueError):
        return None
    return result if isinstance(result, dict) else None


def _store_cache_key(
    conn: Any, tenant_id: str, run_id: str, cache_key: str,
) -> None:
    if conn is None or not run_id or not cache_key:
        return
    conn.execute(
        "UPDATE report_extraction_runs SET cache_key = ?"
        " WHERE tenant_id = ? AND run_id = ?",
        (cache_key, tenant_id, run_id),
    )
    conn.commit()


_CRITICAL_GROUP_HINTS = (
    "阻水分析", "桥梁涉河参数", "桥墩参数", "穿越工程参数",
    "临河工程参数", "占用水域", "蓄滞洪影响",
)


def _group_is_critical(
    group: dict[str, Any], template: dict[str, Any],
) -> bool:
    if bool(group.get("critical")):
        return True
    title = _group_title(group)
    configured = {
        str(item) for item in template.get("criticalGroups") or []
    }
    return title in configured or any(hint in title for hint in _CRITICAL_GROUP_HINTS)


def _template_brief(template: dict[str, Any]) -> str:
    lines: list[str] = []
    for cat in template.get("categories") or []:
        if isinstance(cat, dict):
            lines.append(f"- {cat.get('code')}：{cat.get('name')}")
    forbidden = "、".join(str(item) for item in template.get("forbiddenCodes") or [])
    if forbidden:
        lines.append(f"禁止输出编码：{forbidden}")
    return "\n".join(lines)


def _system_prompt() -> str:
    return (
        "你是洪水影响评价（洪评）报告结构化抽取助手。"
        "必须只依据给定报告片段抽取，不要猜测、补全或编造。"
        "未在当前片段中明确出现的字段直接省略，不要用 null 或空字符串占位。"
        "依据原文必须来自当前片段，长度不超过30字；依据页码使用片段中的 [[PAGE N]] 页码。"
        "输出必须是合法 JSON 对象，不要输出 Markdown 代码块、注释或解释文字。"
        "报告中的同义表述应归一到模板指定的中文字段名；字段名必须严格使用模板字段名。"
    )


def _group_title(group: dict[str, Any]) -> str:
    return str(group.get("title") or group.get("标题") or group.get("分组") or "其他")


def _group_fields(group: dict[str, Any]) -> list[str]:
    raw = group.get("fields") if "fields" in group else group.get("字段")
    return [str(item) for item in raw or []]


def _group_repeat(group: dict[str, Any]) -> str:
    return str(group.get("repeat") or group.get("重复对象") or "").strip()


def _group_object_keys(group: dict[str, Any]) -> list[str]:
    raw = group.get("objectKeys") or group.get("对象识别键") or []
    return [str(item) for item in raw]


def _group_prompt(
    *,
    group: dict[str, Any],
    chunk_text: str,
    category_name: str = "",
    field_subset: list[str] | None = None,
    repair: bool = False,
) -> str:
    title = _group_title(group)
    fields = list(field_subset or _group_fields(group))
    repeat = _group_repeat(group)
    keys = _group_object_keys(group)
    scope = f"工程大类：{category_name}；" if category_name else "报告公共信息；"
    lines = [
        f"{scope}当前分组：{title}",
        "允许输出的字段名（只能使用以下字段，不能改名或新增字段）：",
        "、".join(str(item) for item in fields),
        "",
    ]
    if repeat:
        lines.append(
            f"这是表格/重复对象分组（对象类型：{repeat}；识别键：{'、'.join(str(k) for k in keys)}）。"
            "必须逐个对象输出到「对象」数组，每个对象有「字段」数组，不要把多个对象合并。"
        )
        lines.append(
            '输出格式：{"分组":"' + title + '","对象":[{"字段":['
            '{"字段名":"...","值":"...","单位":null,"依据页码":[1],"依据原文":"..."}]}]}'
        )
    else:
        lines.append(
            '输出格式：{"分组":"' + title + '","字段":['
            '{"字段名":"...","值":"...","单位":null,"依据页码":[1],"依据原文":"..."}]}'
        )
    lines.append(
        "只输出当前片段中明确出现的字段；没有出现的字段直接不输出；"
        "单个字段没有依据页码或原文时仍需输出字段并尽量填写页码，依据原文不要编造。"
    )
    if repair:
        lines.append("上一次输出不是合法的完整 JSON。请重新输出一个完整的合法 JSON 对象，不要省略字段或截断括号。")
    lines.append("")
    lines.append("报告片段：")
    lines.append(chunk_text)
    return "\n".join(lines)


def _split_terms(name: str) -> set[str]:
    raw = str(name or "").strip()
    terms: set[str] = set()
    if len(raw) >= 2:
        terms.add(raw)
    base = _PAREN.sub("", raw).strip()
    if len(base) >= 2:
        terms.add(base)
    pieces = {raw, base}
    for item in list(pieces):
        for part in _TERM_SPLIT.split(item):
            part = part.strip()
            if len(part) < 2:
                continue
            terms.add(part)
            stripped = part
            changed = True
            while changed:
                changed = False
                for prefix in _STRIP_PREFIX:
                    if stripped.startswith(prefix) and len(stripped) - len(prefix) >= 2:
                        stripped = stripped[len(prefix):]
                        changed = True
                        break
            for suffix in _STRIP_SUFFIX:
                if stripped.endswith(suffix) and len(stripped) - len(suffix) >= 2:
                    stripped = stripped[:-len(suffix)]
            if len(stripped) >= 2:
                terms.add(stripped)
    return terms


def _group_terms(group: dict[str, Any]) -> set[str]:
    terms = _split_terms(_group_title(group))
    for field in _group_fields(group):
        terms |= _split_terms(field)
    return terms


def _match_count(text: str, terms: set[str]) -> int:
    return sum(1 for term in terms if term and term in text)


def _front_text(
    chunks: list[dict[str, Any]], *, limit: int | None = None,
) -> str:
    parts: list[str] = []
    total = 0
    for chunk in chunks:
        text = str(chunk.get("text") or "").strip()
        if not text:
            continue
        if limit is not None and total + len(text) > limit:
            remaining = limit - total
            if remaining > 200:
                parts.append(text[:remaining])
            break
        parts.append(text)
        total += len(text) + 2
    return "\n\n".join(parts)


def _focus_chunks(
    chunks: list[dict[str, Any]],
    terms: set[str],
    *,
    limit: int | None = None,
) -> str:
    """Select the most relevant page blocks across all chunks.

    One task per field group carries evidence from the whole report instead
    of issuing an LLM call per selected chunk, which keeps long reports fast
    while still providing focused context.
    """
    if not terms:
        return ""
    scored: list[tuple[int, int, int, list[str]]] = []
    for chunk in chunks:
        text = str(chunk.get("text") or "")
        blocks = [
            block for block in re.split(r"(?=\[\[PAGE \d+\]\])", text)
            if block.strip()
        ]
        cidx = int(chunk.get("index") or 0)
        for bidx, block in enumerate(blocks):
            score = _match_count(block, terms)
            if score > 0:
                scored.append((score, cidx, bidx, blocks))
    if not scored:
        return ""
    candidates: dict[tuple[int, int], tuple[int, str]] = {}
    for score, cidx, bidx, blocks in scored:
        for neighbor in (bidx - 1, bidx, bidx + 1):
            if not 0 <= neighbor < len(blocks):
                continue
            key = (cidx, neighbor)
            if key in candidates:
                continue
            weight = score if neighbor == bidx else max(1, score - 1)
            candidates[key] = (weight, blocks[neighbor])
    selected: list[tuple[tuple[int, int], str]] = []
    total = 0
    for key, (_weight, block) in sorted(
        candidates.items(),
        key=lambda item: (-item[1][0], item[0][0], item[0][1]),
    ):
        if limit is not None and total + len(block) > limit:
            remaining = limit - total
            if remaining > 300:
                selected.append((key, block[:remaining]))
            break
        selected.append((key, block))
        total += len(block) + 2
    selected.sort(key=lambda item: item[0])
    return "\n\n".join(block for _key, block in selected)


def _parse_json_text(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if not text:
        return None
    text = _CODE_FENCE.sub("", text).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(text[start:end + 1])
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _resolve_gateway(
    conn: Any, tenant_id: str, model_hint: str | None,
    provider_id: str | None = None,
) -> tuple[Any, str, int, str]:
    from polyopus.domains.models.router import ModelRouter

    resolved = ModelRouter(conn, tenant_id=tenant_id).resolve(
        model_hint, provider_id=provider_id,
    )
    max_tokens = int(getattr(resolved.caps, "max_output_tokens", 4096) or 4096)
    return (
        resolved.gateway, resolved.model, max(1024, min(6000, max_tokens)),
        str(resolved.provider_id or ""),
    )


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _pages(value: Any) -> list[int]:
    out: list[int] = []
    if isinstance(value, int) and not isinstance(value, bool):
        out.append(value)
    elif isinstance(value, str):
        for token in re.split(r"[,，、\s]+", value.strip()):
            if token.isdigit():
                out.append(int(token))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, int) and not isinstance(item, bool):
                out.append(item)
            elif isinstance(item, str) and item.strip().isdigit():
                out.append(int(item.strip()))
    result: list[int] = []
    for page in out:
        if page > 0 and page not in result:
            result.append(page)
    return result[:20]


def _clean_quote(value: Any, limit: int = 30) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = _DATA_URL.sub("", text).strip()
    return text[:limit]


def _confidence(raw: dict[str, Any]) -> float | None:
    value = raw.get("confidence", raw.get("置信度"))
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, number))


def _normalize_value(text: str, unit: str | None = None) -> str:
    """Normalize numeric report values without losing the raw value."""
    cleaned = text.strip().replace(",", "").replace("，", "")
    match = re.match(r"^[约≈~]?\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+))", cleaned)
    if not match:
        return text.strip()
    try:
        number = Decimal(match.group(1))
    except InvalidOperation:
        return text.strip()
    normalized = format(number.normalize(), "f")
    if normalized in ("-0", ""):
        normalized = "0"
    return normalized


def _bbox(value: object) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return None
    try:
        return [round(float(item), 2) for item in value[:4]]
    except (TypeError, ValueError):
        return None


def _canonical_key(name: str) -> str:
    return re.sub(r"[\s（）()\-_【】\[\]]+", "", str(name or "")).lower()


def _canonical_map(fields: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    full: dict[str, str] = {}
    base: dict[str, str] = {}
    for field in fields:
        key = _canonical_key(field)
        full[key] = field
        base_key = _canonical_key(_PAREN.sub("", field))
        if base_key:
            base.setdefault(base_key, field)
    return full, base


def _canonical_name(raw: str, full: dict[str, str], base: dict[str, str]) -> str:
    name = str(raw or "").strip()
    key = _canonical_key(name)
    if key in full:
        return full[key]
    base_key = _canonical_key(_PAREN.sub("", name))
    if base_key in base:
        return base[base_key]
    matches = [field for key2, field in full.items() if key and key2 in key]
    if len(matches) == 1:
        return matches[0]
    return ""


def _field_item(
    raw: dict[str, Any],
    full: dict[str, str] | None = None,
    base: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    raw_name = _as_text(
        raw.get("字段名") or raw.get("字段") or raw.get("名称") or raw.get("name")
    )
    if not raw_name:
        return None
    name = _canonical_name(raw_name, full or {}, base or {}) if full else raw_name
    if not name:
        return None
    value = raw.get("值")
    if value is None and "value" in raw:
        value = raw.get("value")
    text = _as_text(value)
    if not text or text.lower() in ("null", "none", "未提及", "未明确", "无"):
        return None
    unit = _as_text(raw.get("单位") or raw.get("unit")) or None
    pages = _pages(raw.get("依据页码") or raw.get("页码") or raw.get("pages"))
    quote = _clean_quote(raw.get("依据原文") or raw.get("原文") or raw.get("quote"))
    confidence = _confidence(raw)
    bbox = _bbox(raw.get("bbox"))
    return {
        "字段名": name,
        "值": text,
        "单位": unit,
        "依据页码": pages,
        "依据原文": quote,
        "校验状态": "unverified",
        # P1-09 structured field contract (kept alongside the legacy Chinese
        # keys so existing report/export consumers remain compatible).
        "value_raw": text,
        "value_normalized": _normalize_value(text, unit),
        "unit": unit,
        "pages": pages,
        "quote": quote,
        "bbox": bbox,
        "confidence": confidence,
        "status": "unverified",
    }


def _field_list(
    raw: Any,
    full: dict[str, str] | None = None,
    base: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                if any(k in entry for k in ("字段名", "字段", "名称", "name")):
                    item = _field_item(entry, full, base)
                    if item is not None:
                        out.append(item)
                else:
                    for key, value in entry.items():
                        if str(key) in ("关键字", "类型"):
                            continue
                        merged = {"字段名": key, **(value if isinstance(value, dict) else {"值": value})}
                        item = _field_item(merged, full, base)
                        if item is not None:
                            out.append(item)
    elif isinstance(raw, dict):
        for key, value in raw.items():
            if str(key) in ("字段名", "值", "单位", "依据页码", "依据原文", "关键字"):
                continue
            merged = {"字段名": key, **(value if isinstance(value, dict) else {"值": value})}
            item = _field_item(merged, full, base)
            if item is not None:
                out.append(item)
    # dedupe same field names inside one model response, prefer richer item
    deduped: dict[str, dict[str, Any]] = {}
    for item in out:
        name = str(item.get("字段名") or "")
        existing = deduped.get(name)
        if existing is None or _field_score(item) > _field_score(existing):
            deduped[name] = item
    return list(deduped.values())


def _normalize_object(
    raw: Any,
    full: dict[str, str] | None = None,
    base: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if "字段" in raw:
        fields = _field_list(raw.get("字段"), full, base)
    elif "fields" in raw:
        fields = _field_list(raw.get("fields"), full, base)
    else:
        fields = _field_list(raw, full, base)
    if not fields:
        return None
    return {"字段": fields}


def _normalize_group(
    raw: Any,
    template_group: dict[str, Any] | None,
    *,
    field_subset: list[str] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    template_group = template_group or {}
    fields_all = list(field_subset or template_group.get("fields") or [])
    full, base = _canonical_map(fields_all)
    title = _as_text(
        raw.get("标题") or raw.get("分组") or raw.get("title") or raw.get("group")
    ) or str(template_group.get("title") or "其他")
    if template_group.get("title"):
        title = str(template_group.get("title"))
    fields = _field_list(raw.get("字段") if "字段" in raw else raw.get("内容"), full, base)
    raw_objects = raw.get("对象") or raw.get("items") or raw.get("children")
    objects: list[dict[str, Any]] = []
    if isinstance(raw_objects, list):
        for entry in raw_objects:
            obj = _normalize_object(entry, full, base)
            if obj is not None:
                objects.append(obj)
    elif isinstance(raw_objects, dict):
        obj = _normalize_object(raw_objects, full, base)
        if obj is not None:
            objects.append(obj)
    if template_group.get("repeat") and not objects and fields:
        objects = [{"字段": fields}]
        fields = []
    if not fields and not objects:
        return None
    group: dict[str, Any] = {"分组": title}
    if fields:
        group["字段"] = fields
    if objects:
        group["对象"] = objects
    return group


def _group_lookup(template_groups: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        str(group.get("title") or ""): group
        for group in template_groups
        if isinstance(group, dict) and group.get("title")
    }


def _category_maps(template: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    by_code: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for cat in template.get("categories") or []:
        if not isinstance(cat, dict):
            continue
        code = str(cat.get("code") or "")
        name = str(cat.get("name") or "")
        if code:
            by_code[code] = name or code
            if name:
                by_name[name] = code
    return by_code, by_name


def _parse_categories(
    raw: dict[str, Any], template: dict[str, Any],
) -> list[dict[str, Any]]:
    by_code, by_name = _category_maps(template)
    out: list[dict[str, Any]] = []
    raw_cats = raw.get("工程大类")
    if not isinstance(raw_cats, list):
        return out
    for entry in raw_cats:
        if not isinstance(entry, dict):
            continue
        code_raw = _as_text(entry.get("编码") or entry.get("code") or entry.get("大类名称"))
        code = code_raw if code_raw in by_code else by_name.get(code_raw, "")
        if not code:
            continue
        evidence: list[dict[str, Any]] = []
        raw_ev = entry.get("依据")
        ev_entries = raw_ev if isinstance(raw_ev, list) else [raw_ev]
        for item in ev_entries:
            if isinstance(item, dict):
                page = _pages(item.get("页码"))
                quote = _clean_quote(item.get("原文"))
                if page or quote:
                    evidence.append({"页码": page, "原文": quote})
            elif isinstance(item, str) and item.strip():
                evidence.append({"页码": [], "原文": _clean_quote(item)})
        conf_raw = entry.get("置信度")
        try:
            confidence = float(conf_raw) if conf_raw is not None else 0.8
        except (TypeError, ValueError):
            confidence = 0.8
        out.append({
            "大类名称": by_code[code],
            "编码": code,
            "置信度": max(0.0, min(1.0, confidence)),
            "判定路由": str(entry.get("判定路由") or "报告正文识别"),
            "依据": evidence,
        })
    return out


def _parse_group_response(
    raw: dict[str, Any],
    template_group: dict[str, Any],
    *,
    field_subset: list[str] | None = None,
) -> dict[str, Any] | None:
    candidate: Any = raw
    if isinstance(raw.get("分组"), list):
        title = str(template_group.get("title") or "")
        candidate = next(
            (
                entry for entry in raw["分组"]
                if isinstance(entry, dict)
                and str(entry.get("分组") or entry.get("标题") or "") == title
            ),
            raw["分组"][0] if raw["分组"] else raw,
        )
    elif isinstance(raw.get("分组"), str) and "字段" not in raw and "对象" not in raw:
        for key in ("内容", "数据", "结果"):
            if isinstance(raw.get(key), dict):
                candidate = raw[key]
                break
    return _normalize_group(candidate, template_group, field_subset=field_subset)


def _field_score(item: dict[str, Any]) -> int:
    confidence = item.get("confidence")
    try:
        confidence_score = int(max(0.0, min(1.0, float(str(confidence)))) * 1000)
    except (TypeError, ValueError):
        confidence_score = 0
    return (
        confidence_score
        + (20 if item.get("依据原文") or item.get("quote") else 0)
        + len(item.get("依据页码") or item.get("pages") or []) * 20
        + (30 if item.get("bbox") else 0)
        + (10 if item.get("单位") or item.get("unit") else 0)
    )


def _merge_fields(
    target: list[dict[str, Any]], incoming: list[dict[str, Any]],
) -> None:
    # compact existing duplicates first
    deduped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in target:
        name = str(item.get("字段名") or "")
        if not name:
            continue
        if name not in deduped:
            order.append(name)
            deduped[name] = item
    target[:] = [deduped[name] for name in order]
    by_name = {str(item.get("字段名") or ""): item for item in target}

    def signature(item: dict[str, Any]) -> tuple[Any, ...]:
        return (
            str(item.get("值") or item.get("value_raw") or ""),
            str(item.get("单位") or item.get("unit") or ""),
            tuple(item.get("依据页码") or item.get("pages") or []),
            str(item.get("依据原文") or item.get("quote") or ""),
        )

    def conflict_entry(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "值": str(item.get("值") or item.get("value_raw") or ""),
            "单位": item.get("单位") or item.get("unit"),
            "依据页码": list(
                item.get("依据页码") or item.get("pages") or [],
            ),
            "依据原文": str(item.get("依据原文") or item.get("quote") or ""),
            "confidence": item.get("confidence"),
            "依据": item.get("依据") or [],
        }

    for item in incoming:
        name = str(item.get("字段名") or "")
        if not name:
            continue
        existing = by_name.get(name)
        if existing is None:
            target.append(item)
            by_name[name] = item
            continue
        if signature(item) == signature(existing):
            if _field_score(item) > _field_score(existing):
                existing.clear()
                existing.update(item)
            continue
        conflicts: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for source in (
            *(existing.get("冲突") or []),
            conflict_entry(existing),
            conflict_entry(item),
            *(item.get("冲突") or []),
        ):
            if not isinstance(source, dict):
                continue
            key = (
                str(source.get("值") or ""),
                str(source.get("单位") or ""),
                tuple(source.get("依据页码") or []),
                str(source.get("依据原文") or ""),
            )
            if key in seen:
                continue
            seen.add(key)
            conflicts.append(dict(source))
        if _field_score(item) > _field_score(existing):
            chosen = dict(item)
            chosen["冲突"] = conflicts
            chosen["存在冲突"] = True
            existing.clear()
            existing.update(chosen)
        else:
            existing["冲突"] = conflicts
            existing["存在冲突"] = True


def _object_key(object_fields: list[dict[str, Any]], keys: list[str]) -> str:
    by_name = {str(item.get("字段名") or ""): str(item.get("值") or "") for item in object_fields}
    parts = [by_name.get(key, "").strip() for key in keys]
    if any(parts):
        return "|".join(parts)
    return "|".join(
        f"{item.get('字段名')}={item.get('值')}"
        for item in sorted(object_fields, key=lambda x: str(x.get("字段名") or ""))
    )


def _map_fields(fields: list[dict[str, Any]]) -> dict[str, str]:
    return {
        str(item.get("字段名") or ""): str(item.get("值") or "").strip()
        for item in fields
        if str(item.get("字段名") or "")
    }


def _match_object(
    obj_fields: list[dict[str, Any]],
    existing: list[dict[str, Any]],
    keys: list[str],
) -> dict[str, Any] | None:
    incoming_map = _map_fields(obj_fields)
    best: tuple[int, dict[str, Any]] | None = None
    for candidate in existing:
        candidate_map = _map_fields(list(candidate.get("字段") or []))
        if keys:
            common = [
                key for key in keys
                if incoming_map.get(key) and candidate_map.get(key)
            ]
            present = [key for key in keys if incoming_map.get(key)]
            if common and all(incoming_map[key] == candidate_map[key] for key in common):
                score = len(common) + sum(
                    1 for key in present if key not in candidate_map
                )
                if best is None or score > best[0]:
                    best = (score, candidate)
            elif not common and any(
                candidate_map.get(key) == incoming_map.get(key)
                for key in keys
                if incoming_map.get(key)
            ):
                if best is None:
                    best = (1, candidate)
        elif _object_key(list(candidate.get("字段") or []), []) == _object_key(obj_fields, []):
            best = (1, candidate)
            break
    return best[1] if best is not None else None


def _merge_objects(
    target: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    keys: list[str],
) -> None:
    for obj in incoming:
        obj_fields = list(obj.get("字段") or [])
        existing = _match_object(obj_fields, target, keys)
        if existing is None:
            target.append(obj)
        else:
            target_fields = existing.setdefault("字段", [])
            if isinstance(target_fields, list):
                _merge_fields(target_fields, obj_fields)


def _merge_groups(
    target: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    template_groups: list[dict[str, Any]],
) -> None:
    lookups = _group_lookup(template_groups)
    by_title = {str(group.get("分组") or ""): group for group in target}
    for group in incoming:
        title = str(group.get("分组") or "其他")
        existing = by_title.get(title)
        if existing is None:
            clone: dict[str, Any] = {"分组": title}
            if group.get("字段"):
                clone["字段"] = []
                _merge_fields(clone["字段"], list(group.get("字段") or []))
            if group.get("对象"):
                keys = list((lookups.get(title) or {}).get("objectKeys") or [])
                clone["对象"] = []
                _merge_objects(clone["对象"], list(group.get("对象") or []), keys)
            target.append(clone)
            by_title[title] = clone
            existing = clone
        else:
            if group.get("字段"):
                existing_fields = existing.setdefault("字段", [])
                if not isinstance(existing_fields, list):
                    existing_fields = []
                    existing["字段"] = existing_fields
                _merge_fields(existing_fields, list(group.get("字段") or []))
            if group.get("对象"):
                keys = list((lookups.get(title) or {}).get("objectKeys") or [])
                existing_objects = existing.setdefault("对象", [])
                if not isinstance(existing_objects, list):
                    existing_objects = []
                    existing["对象"] = existing_objects
                _merge_objects(existing_objects, list(group.get("对象") or []), keys)


def _heuristic_categories(
    report: report_parser.ParsedReport, template: dict[str, Any],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for cat in template.get("categories") or []:
        if not isinstance(cat, dict):
            continue
        keywords = [str(item) for item in cat.get("keywords") or [] if str(item).strip()]
        matched: list[tuple[str, int, str]] = []
        for keyword in keywords:
            for page in report.pages:
                idx = page.text.find(keyword)
                if idx < 0:
                    continue
                snippet = _clean_quote(page.text[max(0, idx - 10): idx + 30])
                matched.append((keyword, page.page, snippet))
                break
        distinct = {item[0] for item in matched}
        if len(distinct) < 2:
            continue
        evidence = [
            {"页码": [page_no], "原文": snippet}
            for _keyword, page_no, snippet in matched[:4]
        ]
        out.append({
            "大类名称": str(cat.get("name") or cat.get("code") or ""),
            "编码": str(cat.get("code") or ""),
            "置信度": min(0.85, 0.55 + 0.05 * len(distinct)),
            "判定路由": "关键词辅助识别",
            "依据": evidence,
        })
    return out


def _merge_categories(
    model_categories: list[dict[str, Any]],
    heuristic: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_code: dict[str, dict[str, Any]] = {}
    for item in [*model_categories, *heuristic]:
        code = str(item.get("编码") or "")
        if not code:
            continue
        existing = by_code.get(code)
        if existing is None:
            by_code[code] = {
                **item,
                "依据": list(item.get("依据") or []),
            }
            continue
        existing["置信度"] = max(
            float(existing.get("置信度") or 0),
            float(item.get("置信度") or 0),
        )
        if str(existing.get("判定路由")) != "报告正文片段识别":
            existing["判定路由"] = str(item.get("判定路由") or existing.get("判定路由"))
        seen = {
            (tuple(ev.get("页码") or []), str(ev.get("原文") or ""))
            for ev in existing.get("依据") or []
        }
        for ev in item.get("依据") or []:
            key = (tuple(ev.get("页码") or []), str(ev.get("原文") or ""))
            if key not in seen:
                existing.setdefault("依据", []).append(ev)
                seen.add(key)
    return list(by_code.values())


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[^\w]+", "", text, flags=re.UNICODE).lower()


def _verify_evidence(
    result: dict[str, Any], report: report_parser.ParsedReport,
) -> list[str]:
    pages = report_parser.page_texts(report)
    normalized_pages = {page: _normalize_for_match(text) for page, text in pages.items()}
    blocks_by_page = {page.page: page.blocks for page in report.pages}
    warnings: list[str] = []

    def locate(page_numbers: list[int], needle: str) -> dict[str, Any] | None:
        for page in page_numbers:
            for block in blocks_by_page.get(page, []):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "table":
                    for cell in block.get("cells") or []:
                        if not isinstance(cell, dict):
                            continue
                        if needle in _normalize_for_match(str(cell.get("text") or "")):
                            return {
                                "bbox": cell.get("bbox") or block.get("bbox"),
                                "anchor": cell.get("anchor") or block.get("anchor"),
                                "tableId": block.get("tableId"),
                                "row": cell.get("row"),
                                "col": cell.get("col"),
                            }
                    continue
                if needle in _normalize_for_match(str(block.get("text") or "")):
                    return {
                        "bbox": block.get("bbox"),
                        "anchor": block.get("anchor"),
                    }
        return None

    def verify_field(item: dict[str, Any]) -> None:
        name = str(item.get("字段名") or "")
        item.setdefault("value_raw", str(item.get("值") or ""))
        item.setdefault(
            "value_normalized",
            _normalize_value(
                str(item.get("value_raw") or ""),
                str(item.get("单位") or item.get("unit") or "") or None,
            ),
        )
        item.setdefault("unit", item.get("单位"))
        item.setdefault("quote", str(item.get("依据原文") or ""))
        item.setdefault("pages", list(item.get("依据页码") or []))

        def set_status(value: str) -> None:
            item["校验状态"] = value
            item["status"] = value

        set_status("unverified")
        quote = str(item.get("依据原文") or "").strip()
        cited = [
            int(page) for page in item.get("依据页码") or []
            if isinstance(page, int) and not isinstance(page, bool)
        ]
        if not quote:
            warnings.append(f"字段缺少依据原文：{name}")
            return
        needle = _normalize_for_match(quote)
        if not needle:
            item["依据原文"] = ""
            warnings.append(f"字段依据原文无效：{name}")
            return
        if not cited:
            warnings.append(f"字段缺少依据页码：{name}")
            return
        valid_pages = [page for page in cited if page in pages]
        invalid_pages = [page for page in cited if page not in pages]
        if invalid_pages and not valid_pages:
            set_status("conflict")
            warnings.append(f"字段依据页码越界：{name}")
            return
        matched_cited = [
            page for page in valid_pages
            if needle in normalized_pages.get(page, "")
        ]
        if matched_cited:
            located = locate(valid_pages, needle)
            if located:
                item.update({key: value for key, value in located.items() if value is not None})
            if invalid_pages:
                set_status("conflict")
                item["匹配页码"] = matched_cited
                warnings.append(f"字段依据页码部分越界：{name}")
            else:
                set_status("verified")
            return
        found = sorted(
            page for page, text in normalized_pages.items()
            if needle in text
        )
        if found:
            # The quote exists, but not on the page the model claimed. Keep
            # both facts: this is a citation conflict, not a trusted value.
            set_status("conflict")
            item["匹配页码"] = found[:20]
            located = locate(found, needle)
            if located:
                item.update({key: value for key, value in located.items() if value is not None})
            warnings.append(f"字段依据页码不匹配：{name}")
            return
        # Keep the extracted value for review, but it has no verbatim support.
        warnings.append(f"字段未在原文中匹配到依据：{name}")
        item["依据原文"] = ""

    def verify_group(group: dict[str, Any]) -> None:
        for item in group.get("字段") or []:
            if isinstance(item, dict):
                verify_field(item)
        for obj in group.get("对象") or []:
            if not isinstance(obj, dict):
                continue
            for item in obj.get("字段") or []:
                if isinstance(item, dict):
                    verify_field(item)

    for group in result.get("报告公共信息") or []:
        if isinstance(group, dict):
            verify_group(group)
    for groups in (result.get("大类内容") or {}).values():
        for group in groups or []:
            if isinstance(group, dict):
                verify_group(group)
    return warnings[:50]


def _ordered_groups(
    groups: list[dict[str, Any]], template_groups: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    order = {
        str(group.get("title") or ""): index
        for index, group in enumerate(template_groups)
        if isinstance(group, dict)
    }
    return sorted(
        groups,
        key=lambda group: order.get(str(group.get("分组") or ""), 10_000),
    )


def _build_result(
    *,
    report: report_parser.ParsedReport,
    template: dict[str, Any],
    categories: list[dict[str, Any]],
    public_groups: list[dict[str, Any]],
    content: dict[str, list[dict[str, Any]]],
    warnings: list[str],
) -> dict[str, Any]:
    ordered_categories = [
        cat for cat in template.get("categories") or []
        if isinstance(cat, dict) and any(
            item.get("编码") == cat.get("code") for item in categories
        )
    ]
    category_order = {
        str(cat.get("code") or ""): index
        for index, cat in enumerate(ordered_categories)
    }
    categories.sort(key=lambda item: category_order.get(str(item.get("编码") or ""), 999))
    public_template = list(template.get("publicGroups") or [])
    result: dict[str, Any] = {
        "模板编号": str(template.get("id") or ""),
        "模板名称": str(template.get("name") or ""),
        "报告信息": {
            "文件名": report.filename,
            "SHA256": report.sha256,
            "页数": report.page_count,
            "解析器": report.parser,
        },
        "工程大类": categories,
        "分类依据": [
            f"{item.get('大类名称')}（{item.get('编码')}）："
            + "；".join(
                f"第{'/'.join(str(p) for p in ev.get('页码') or [])}页 {ev.get('原文') or ''}".strip()
                for ev in (item.get("依据") or [])[:3]
            )
            for item in categories
        ],
        "报告公共信息": _ordered_groups(public_groups, public_template),
        "大类内容": {
            code: _ordered_groups(
                groups,
                list(
                    (report_template.category_by_code(template, code) or {}).get("groups")
                    or []
                ),
            )
            for code, groups in content.items()
            if any(item.get("编码") == code for item in categories)
        },
        "风险提示": [],
        "警告": warnings,
    }
    return result


def _split_chunk_text(text: str) -> list[str]:
    blocks = re.split(r"(?=\[\[PAGE \d+\]\])", text)
    blocks = [block for block in blocks if block.strip()]
    if len(blocks) >= 2:
        mid = len(blocks) // 2
        return ["".join(blocks[:mid]), "".join(blocks[mid:])]
    lines = text.splitlines()
    if len(lines) >= 6:
        mid = len(lines) // 2
        return ["\n".join(lines[:mid]), "\n".join(lines[mid:])]
    return [text]


def _merge_group_parts(
    merged: list[dict[str, Any]], group: dict[str, Any],
) -> dict[str, Any] | None:
    combined: dict[str, Any] = {"分组": _group_title(group)}
    if _group_repeat(group):
        combined["对象"] = []
        keys = _group_object_keys(group)
        for item in merged:
            _merge_objects(
                list(combined["对象"]), list(item.get("对象") or []), keys,
            )
        if not combined["对象"]:
            del combined["对象"]
    else:
        combined["字段"] = []
        for item in merged:
            _merge_fields(list(combined["字段"]), list(item.get("字段") or []))
        if not combined["字段"]:
            del combined["字段"]
    return combined if ("字段" in combined or "对象" in combined) else None


def _looks_like_group_response(
    parsed: dict[str, Any], group: dict[str, Any],
) -> bool:
    title = _group_title(group)
    if isinstance(parsed.get("分组"), list):
        return any(
            isinstance(item, dict)
            and str(item.get("分组") or item.get("标题") or "") == title
            for item in parsed["分组"]
        )
    if parsed.get("分组") == title or parsed.get("标题") == title:
        return True
    return "字段" in parsed or "对象" in parsed or "字段" not in parsed and "分组" in parsed


async def _extract_group_text(
    call: AsyncCaller,
    *,
    group: dict[str, Any],
    chunk_text: str,
    category_name: str = "",
    field_subset: list[str] | None = None,
    depth: int = 0,
) -> dict[str, Any] | None:
    # P1-09: a long focus context is covered by multiple windows, not passed
    # through a 14K truncation.  Each window keeps all page blocks selected by
    # the group index and the recursive merge preserves every field/object.
    if len(chunk_text) > _FOCUS_CHARS and depth < 2:
        parts = _split_chunk_text(chunk_text)
        if len(parts) <= 1:
            mid = len(chunk_text) // 2
            parts = [chunk_text[:mid], chunk_text[mid:]]
        merged_parts: list[dict[str, Any]] = []
        for part in parts:
            if not part.strip():
                continue
            sub = await _extract_group_text(
                call,
                group=group,
                chunk_text=part,
                category_name=category_name,
                field_subset=field_subset,
                depth=depth + 1,
            )
            if sub is not None:
                merged_parts.append(sub)
        if merged_parts:
            return _merge_group_parts(merged_parts, group)
    system = _system_prompt()
    user = _group_prompt(
        group=group,
        chunk_text=chunk_text,
        category_name=category_name,
        field_subset=field_subset,
    )
    raw = await call(system, user)
    parsed = _parse_json_text(raw)
    if parsed is not None:
        if validate_group_response(parsed):
            parsed = None
    if parsed is not None:
        normalized = _parse_group_response(parsed, group, field_subset=field_subset)
        if normalized is not None:
            return normalized
        if _looks_like_group_response(parsed, group):
            return None
    # One repair retry with explicit JSON instruction.
    repair_user = _group_prompt(
        group=group,
        chunk_text=chunk_text,
        category_name=category_name,
        field_subset=field_subset,
        repair=True,
    )
    raw = await call(system, repair_user)
    parsed = _parse_json_text(raw)
    if parsed is not None:
        if validate_group_response(parsed):
            parsed = None
    if parsed is not None:
        normalized = _parse_group_response(parsed, group, field_subset=field_subset)
        if normalized is not None:
            return normalized
        if _looks_like_group_response(parsed, group):
            return None
    if depth >= 2:
        return None
    parts = _split_chunk_text(chunk_text)
    if len(parts) <= 1:
        return None
    merged: list[dict[str, Any]] = []
    for part in parts:
        sub = await _extract_group_text(
            call,
            group=group,
            chunk_text=part,
            category_name=category_name,
            field_subset=field_subset,
            depth=depth + 1,
        )
        if sub is not None:
            merged.append(sub)
    if not merged:
        return None
    return _merge_group_parts(merged, group)


async def _classify_async(
    call: AsyncCaller,
    report: report_parser.ParsedReport,
    template: dict[str, Any],
) -> list[dict[str, Any]]:
    lines: list[str] = []
    for page in report.pages:
        sample_lines = [
            line.strip() for line in page.text.splitlines()[:4] if line.strip()
        ]
        if not sample_lines:
            continue
        sample = " / ".join(sample_lines)[:140]
        lines.append(f"第{page.page}页: {sample}")
        if sum(len(item) for item in lines) > 10_000:
            break
    user = (
        "这是报告分类任务。只判断报告属于以下哪些工程大类，返回 JSON："
        '{"工程大类":[{"编码":"允许的code","置信度":0.0,"依据":[{"页码":1,"原文":"不超过30字原文"}]}]}\n'
        "只输出有明确正文证据的大类；一个报告可以属于多个大类；禁止输出未列出的编码。\n"
        + _template_brief(template)
        + "\n\n报告目录/页面摘要：\n"
        + "\n".join(lines)
    )
    raw = await call(_system_prompt(), user)
    parsed = _parse_json_text(raw)
    if parsed is None:
        return []
    return _parse_categories(parsed, template)


def _group_missing_fields(
    group: dict[str, Any], existing: dict[str, Any] | None,
) -> list[str]:
    fields = _group_fields(group)
    present: set[str] = set()
    if existing:
        for item in existing.get("字段") or []:
            present.add(str(item.get("字段名") or ""))
        for obj in existing.get("对象") or []:
            for item in obj.get("字段") or []:
                present.add(str(item.get("字段名") or ""))
    return [field for field in fields if field not in present]


def _build_tasks(
    *,
    chunks: list[dict[str, Any]],
    template: dict[str, Any],
    categories: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    public_fallback = {
        "概述": {"概述", "报告名称", "编制单位", "评价依据", "技术路线", "评价内容"},
        "建设项目基本情况": {"项目名称", "建设单位", "建设地点", "工程规模", "建设方案", "施工组织"},
        "流域与河道基本情况": {"流域", "河道基本情况", "河道概况", "防洪标准", "水文监测", "水工程设施"},
        "河道演变分析": {"河道演变", "演变趋势", "河势"},
        "水文与影响分析计算": {"水文", "影响分析", "壅水", "冲刷", "淤积", "稳定分析"},
        "洪水影响评价": {"洪水影响评价", "影响评价", "行洪影响", "评价"},
        "消除或减轻洪水影响措施": {"消除", "减轻", "措施", "工程措施", "非工程措施"},
        "评价结论与建议": {"结论", "建议", "总体结论", "占补平衡"},
    }
    for group in template.get("publicGroups") or []:
        if not isinstance(group, dict):
            continue
        title = str(group.get("title") or "其他")
        terms = _group_terms(group)
        fallback = {str(item) for item in public_fallback.get(title, set())}
        text = (
            _focus_chunks(chunks, terms)
            or _focus_chunks(chunks, terms | fallback)
            or _front_text(chunks)
        )
        if not text:
            continue
        tasks.append({
            "kind": "public",
            "code": "",
            "group": group,
            "terms": terms | fallback,
            "text": text,
            "categoryName": "",
        })
    for cat in template.get("categories") or []:
        if not isinstance(cat, dict):
            continue
        code = str(cat.get("code") or "")
        if not any(item.get("编码") == code for item in categories):
            continue
        name = str(cat.get("name") or code)
        cat_terms = {str(item) for item in cat.get("keywords") or [] if str(item).strip()}
        for group in cat.get("groups") or []:
            if not isinstance(group, dict):
                continue
            terms = _group_terms(group) | cat_terms
            text = _focus_chunks(chunks, terms)
            if not text:
                continue
            tasks.append({
                "kind": "category",
                "code": code,
                "group": group,
                "terms": terms,
                "text": text,
                "categoryName": name,
            })
    return tasks


def _checkpoint_key(
    task: dict[str, Any], field_subset: list[str] | None = None,
) -> str:
    base = (
        f"{task.get('kind') or ''}:{task.get('code') or ''}:"
        f"{_group_title(task.get('group') or {})}"
    )
    if field_subset:
        base += "|fields:" + ",".join(sorted(str(item) for item in field_subset))
    return base


def _merge_task_result(
    result: dict[str, Any],
    *,
    public_groups: list[dict[str, Any]],
    content: dict[str, list[dict[str, Any]]],
    template: dict[str, Any],
) -> None:
    kind = str(result.get("kind") or "")
    group = result.get("group")
    if not isinstance(group, dict):
        return
    if kind == "public":
        _merge_groups(
            public_groups, [group], list(template.get("publicGroups") or []),
        )
    elif kind == "category":
        code = str(result.get("code") or "")
        cat = report_template.category_by_code(template, code) or {}
        content.setdefault(code, [])
        _merge_groups(content[code], [group], list(cat.get("groups") or []))


def extract_report(
    conn: Any,
    *,
    tenant_id: str,
    report: report_parser.ParsedReport,
    template_id: str = report_template.TEMPLATE_ID,
    model_hint: str | None = None,
    template_snapshot: dict[str, Any] | None = None,
    provider_id: str | None = None,
    run_id: str = "",
    user_id: str | None = None,
    agent_id: str | None = None,
    requested_model: str = "",
    progress: ProgressCallback | None = None,
    model_caller: ModelCaller | None = None,
    concurrency: int = 8,
    checkpoint: dict[str, Any] | None = None,
    on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Extract report fields with group-scoped LLM calls and retries."""
    template = (
        template_snapshot
        if isinstance(template_snapshot, dict) and template_snapshot
        else report_template.load_template(template_id)
    )
    chunks = report_parser.chunk_pages(report)
    if not chunks:
        raise AppError(
            "KB_DOC_PARSE_FAILED",
            details={"reason": "empty_report"},
        )
    warnings: list[str] = []
    checkpoint_meta = {
        "version": 1,
        "sha256": report.sha256,
        "templateId": str(template.get("id") or ""),
        "model": requested_model or model_hint or "",
    }
    state = checkpoint if isinstance(checkpoint, dict) else {}
    if (
        state.get("version") != 1
        or state.get("sha256") != checkpoint_meta["sha256"]
        or state.get("templateId") != checkpoint_meta["templateId"]
        or (
            checkpoint_meta["model"] and state.get("model")
            and state.get("model") != checkpoint_meta["model"]
        )
    ):
        state = dict(checkpoint_meta)
    else:
        state = {
            **checkpoint_meta,
            **state,
            "groups": dict(state.get("groups") or {}),
        }
    state.setdefault("groups", {})

    def flush_checkpoint() -> None:
        if on_checkpoint is not None:
            on_checkpoint(json.loads(json.dumps(state, ensure_ascii=False)))

    resolved_gateway: tuple[Any, str, int, str] | None = None
    if model_caller is None:
        resolved_gateway = _resolve_gateway(
            conn, tenant_id, model_hint, provider_id,
        )
    effective_cache_model = str(
        resolved_gateway[1] if resolved_gateway is not None
        else (requested_model or model_hint or "scripted")
    )
    cache_key = report_cache_key(report, template, effective_cache_model)
    cached = _cached_result(conn, tenant_id, run_id, cache_key)
    if cached is not None:
        cached.setdefault("报告信息", {})["文件名"] = report.filename
        cached["缓存"] = {"hit": True, "key": cache_key}
        _store_cache_key(conn, tenant_id, run_id, cache_key)
        return cached

    def emit(stage: str, percent: float, detail: str = "") -> None:
        if progress is not None:
            progress(stage, max(0.0, min(100.0, percent)), detail)

    emit("extracting", 8, "识别工程大类")
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={"reason": "running_event_loop"},
        )
    async def run_all() -> tuple[
        list[dict[str, Any]], list[dict[str, Any]],
        dict[str, list[dict[str, Any]]], list[dict[str, Any]],
    ]:
        report_budget = _report_budget(conn, tenant_id, run_id)
        if model_caller is not None:
            async def call_local(system: str, user: str) -> str:
                return await asyncio.to_thread(model_caller, system, user)

            call = call_local
        else:
            from polyopus.kernel.models.gateway import (
                ChatMessage,
                FinishDelta,
                ModelRequest,
                TextDelta,
                UsageDelta,
            )

            assert resolved_gateway is not None
            gateway, model, token_limit, actual_provider = resolved_gateway
            call_round = {"value": 0}

            async def call_gateway(system: str, user: str) -> str:
                from polyopus.domains.usage import quota as quota_service
                from polyopus.domains.usage import service as usage_service

                _check_report_budget(
                    conn, tenant_id, run_id, report_budget,
                )
                call_round["value"] += 1
                round_no = call_round["value"]
                if conn is not None:
                    violation = quota_service.check(
                        conn, tenant_id=tenant_id, user_id=user_id,
                        model=model, agent_id=agent_id,
                    )
                    if violation is not None:
                        raise AppError(
                            "EXPERT_ACCESS_DENIED" if violation.denied
                            else "QUOTA_EXCEEDED",
                            details=violation.details(),
                        )
                request = ModelRequest(
                    model=model,
                    messages=(
                        ChatMessage(role="system", content=system),
                        ChatMessage(role="user", content=user),
                    ),
                    temperature=0.1,
                    max_output_tokens=token_limit,
                    response_format="json_object",
                    tenant_id=tenant_id,
                )
                parts: list[str] = []
                input_tokens = output_tokens = 0
                cached_tokens = cached_write_tokens = 0
                finish_reason = "stop"
                started = time.monotonic()
                try:
                    async for delta in gateway.stream(request):
                        if isinstance(delta, TextDelta):
                            parts.append(delta.text)
                        elif isinstance(delta, UsageDelta):
                            input_tokens = int(delta.input_tokens or 0)
                            output_tokens = int(delta.output_tokens or 0)
                            cached_tokens = int(delta.cached_tokens or 0)
                            cached_write_tokens = int(
                                delta.cached_write_tokens or 0,
                            )
                        elif isinstance(delta, FinishDelta):
                            finish_reason = str(delta.reason or "stop")
                except BaseException:
                    if conn is not None:
                        usage_service.record_model_attempt(
                            conn,
                            gateway=gateway,
                            request=request,
                            source="report",
                            tenant_id=tenant_id,
                            provider=actual_provider,
                            input_tokens=input_tokens,
                            output_tokens=output_tokens,
                            cached_tokens=cached_tokens,
                            cached_write_tokens=cached_write_tokens,
                            user_id=user_id, agent_id=agent_id,
                            run_id=run_id, round=round_no, attempt=1,
                            requested_model=(
                                requested_model or model_hint or model
                            ),
                            finish_reason="error",
                            attempt_status="failed",
                            duration_ms=int(
                                (time.monotonic() - started) * 1000,
                            ),
                            commit=True,
                        )
                    raise
                if conn is not None:
                    usage_service.record_model_attempt(
                        conn,
                        gateway=gateway,
                        request=request,
                        source="report",
                        tenant_id=tenant_id,
                        provider=actual_provider,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cached_tokens=cached_tokens,
                        cached_write_tokens=cached_write_tokens,
                        user_id=user_id, agent_id=agent_id,
                        run_id=run_id, round=round_no, attempt=1,
                        requested_model=requested_model or model_hint or model,
                        finish_reason=finish_reason,
                        attempt_status="completed",
                        duration_ms=int((time.monotonic() - started) * 1000),
                        commit=True,
                    )
                return "".join(parts)

            call = call_gateway

        cached_categories = state.get("categories")
        if isinstance(cached_categories, list) and cached_categories:
            categories = [
                item for item in cached_categories if isinstance(item, dict)
            ]
            emit("extracting", 14, "复用检查点工程大类")
        else:
            model_categories: list[dict[str, Any]] = []
            try:
                model_categories = await _classify_async(call, report, template)
            except Exception as exc:  # noqa: BLE001 - heuristic fallback
                if _is_fatal_extraction_error(exc):
                    raise
                warnings.append(f"工程大类模型识别失败，使用关键词辅助：{str(exc)[:120]}")
            emit("extracting", 14, "识别工程大类完成")
            heuristic = _heuristic_categories(report, template)
            categories = _merge_categories(model_categories, heuristic)
            state["categories"] = categories
            flush_checkpoint()
        if not categories:
            warnings.append("未识别到明确工程大类，仅尝试抽取报告公共信息")

        tasks = _build_tasks(chunks=chunks, template=template, categories=categories)
        statuses: dict[tuple[str, str, str], dict[str, Any]] = {}

        def register_group(
            kind: str, code: str, group: dict[str, Any],
            status: str = "skipped",
        ) -> None:
            title = _group_title(group)
            key = (kind, code, title)
            statuses[key] = {
                "kind": kind,
                "code": code,
                "group": title,
                "status": status,
                "critical": _group_is_critical(group, template),
            }

        for group in template.get("publicGroups") or []:
            if isinstance(group, dict):
                register_group("public", "", group)
        for cat in template.get("categories") or []:
            code = str(cat.get("code") or "")
            if not any(item.get("编码") == code for item in categories):
                continue
            for group in cat.get("groups") or []:
                if isinstance(group, dict):
                    register_group("category", code, group)
        semaphore = asyncio.Semaphore(max(1, min(8, int(concurrency))))
        checkpoint_lock = asyncio.Lock()
        total = max(1, len(tasks))
        done_count = 0

        async def run_task(
            task: dict[str, Any], field_subset: list[str] | None = None,
        ) -> dict[str, Any]:
            nonlocal done_count
            failed = False
            task_key = _checkpoint_key(task, field_subset)
            cached = state.get("groups", {}).get(task_key)
            if (
                isinstance(cached, dict)
                and str(cached.get("status") or "") == "success"
                and isinstance(cached.get("group"), dict)
            ):
                done_count += 1
                emit(
                    "extracting",
                    14 + 66 * done_count / total,
                    f"复用字段组 {done_count}/{total}",
                )
                return cached

            async def remember(result: dict[str, Any]) -> dict[str, Any]:
                if str(result.get("status") or "") == "success":
                    async with checkpoint_lock:
                        state["groups"][task_key] = result
                        flush_checkpoint()
                return result

            async with semaphore:
                text = str(task.get("text") or "")
                if field_subset:
                    terms: set[str] = set()
                    for field in field_subset:
                        terms |= _split_terms(field)
                    text = _focus_chunks(chunks, terms) or text
                try:
                    group = await _extract_group_text(
                        call,
                        group=task["group"],
                        chunk_text=text,
                        category_name=str(task.get("categoryName") or ""),
                        field_subset=field_subset,
                    )
                except Exception as exc:  # noqa: BLE001
                    if _is_fatal_extraction_error(exc):
                        raise
                    failed = True
                    warnings.append(
                        f"{task['group'].get('title')} 调用失败：{str(exc)[:120]}"
                    )
                    group = None
                finally:
                    done_count += 1
                    emit(
                        "extracting",
                        14 + 66 * done_count / total,
                        f"字段组 {done_count}/{total}",
                    )
                if group is None:
                    outcome = "failed" if failed else "empty"
                    if field_subset:
                        return await remember({
                            "kind": task["kind"],
                            "code": task["code"],
                            "group": None,
                            "group_title": _group_title(task["group"]),
                            "status": outcome,
                        })
                    warnings.append(
                        f"{task['group'].get('title')} 返回非 JSON，已跳过"
                    )
                    return await remember({
                        "kind": task["kind"],
                        "code": task["code"],
                        "group": None,
                        "group_title": _group_title(task["group"]),
                        "status": outcome,
                    })
                return await remember({
                    "kind": task["kind"],
                    "code": task["code"],
                    "group": group,
                    "group_title": _group_title(task["group"]),
                    "status": "success",
                })

        results = await asyncio.gather(*(run_task(task) for task in tasks))
        public_groups: list[dict[str, Any]] = []
        content: dict[str, list[dict[str, Any]]] = {}
        for result in results:
            if isinstance(result, dict):
                key = (
                    str(result.get("kind") or ""),
                    str(result.get("code") or ""),
                    str(result.get("group_title") or ""),
                )
                entry = statuses.setdefault(
                    key, {
                        "kind": key[0], "code": key[1], "group": key[2],
                        "status": "skipped", "critical": False,
                    },
                )
                status = str(result.get("status") or "")
                if status == "success":
                    entry["status"] = "success"
                elif status == "failed" and entry["status"] != "success":
                    entry["status"] = "failed"
                elif status == "empty" and entry["status"] == "skipped":
                    entry["status"] = "empty"
                _merge_task_result(
                    result,
                    public_groups=public_groups,
                    content=content,
                    template=template,
                )

        # Focused follow-up for template fields that are still missing but whose
        # keywords actually occur in a chunk (likely a model omission).
        follow_tasks: list[tuple[dict[str, Any], list[str]]] = []
        def collect_follow(
            group_template: dict[str, Any],
            existing_groups: list[dict[str, Any]],
            kind: str,
            code: str,
            category_name: str,
        ) -> None:
            title = str(group_template.get("title") or "其他")
            existing = next(
                (item for item in existing_groups if item.get("分组") == title),
                None,
            )
            missing = _group_missing_fields(group_template, existing)
            if not missing:
                return
            if len(follow_tasks) >= _MAX_FOLLOW_TASKS:
                return
            field_map = {field: _split_terms(field) for field in missing}
            all_terms: set[str] = set()
            for terms in field_map.values():
                all_terms |= terms
            text = _focus_chunks(chunks, all_terms)
            if not text:
                return
            fields_here = [
                field for field, terms in field_map.items()
                if _match_count(text, terms) > 0
            ]
            if not fields_here:
                return
            follow_terms: set[str] = set()
            for field in fields_here:
                follow_terms |= field_map[field]
            follow_text = _focus_chunks(chunks, follow_terms) or text
            follow_tasks.append((
                {
                    "kind": kind,
                    "code": code,
                    "group": group_template,
                    "terms": follow_terms,
                    "text": follow_text,
                    "categoryName": category_name,
                },
                fields_here,
            ))

        for group in template.get("publicGroups") or []:
            if isinstance(group, dict):
                collect_follow(group, public_groups, "public", "", "")
        for cat in template.get("categories") or []:
            if not isinstance(cat, dict):
                continue
            code = str(cat.get("code") or "")
            if not any(item.get("编码") == code for item in categories):
                continue
            name = str(cat.get("name") or code)
            for group in cat.get("groups") or []:
                if isinstance(group, dict):
                    collect_follow(
                        group, content.get(code, []), "category", code, name,
                    )
        if follow_tasks:
            total_follow = len(follow_tasks)
            follow_done = 0

            async def run_follow(
                task: dict[str, Any], fields: list[str],
            ) -> dict[str, Any]:
                nonlocal follow_done
                failed = False
                async with semaphore:
                    try:
                        group = await _extract_group_text(
                            call,
                            group=task["group"],
                            chunk_text=str(task.get("text") or ""),
                            category_name=str(task.get("categoryName") or ""),
                            field_subset=fields,
                        )
                    except Exception as exc:  # noqa: BLE001
                        if _is_fatal_extraction_error(exc):
                            raise
                        failed = True
                        group = None
                    finally:
                        follow_done += 1
                        emit(
                            "extracting",
                            80 + 8 * follow_done / max(1, total_follow),
                            f"补漏 {follow_done}/{total_follow}",
                        )
                    if group is None:
                        return {
                            "kind": task["kind"],
                            "code": task["code"],
                            "group": None,
                            "group_title": _group_title(task["group"]),
                            "status": "failed" if failed else "empty",
                        }
                    return {
                        "kind": task["kind"],
                        "code": task["code"],
                        "group": group,
                        "group_title": _group_title(task["group"]),
                        "status": "success" if group is not None else "empty",
                    }

            follow_results = await asyncio.gather(
                *(run_follow(task, fields) for task, fields in follow_tasks)
            )
            for result in follow_results:
                if isinstance(result, dict):
                    key = (
                        str(result.get("kind") or ""),
                        str(result.get("code") or ""),
                        str(result.get("group_title") or ""),
                    )
                    entry = statuses.setdefault(
                        key, {
                            "kind": key[0], "code": key[1], "group": key[2],
                            "status": "skipped",
                            "critical": _group_is_critical(
                                {"title": key[2]}, template,
                            ),
                        },
                    )
                    status = str(result.get("status") or "")
                    if status == "success":
                        entry["status"] = "success"
                    elif status == "failed" and entry["status"] != "success":
                        entry["status"] = "failed"
                    _merge_task_result(
                        result,
                        public_groups=public_groups,
                        content=content,
                        template=template,
                    )

        if not categories and not public_groups and not content:
            raise AppError(
                "INTERNAL_ERROR",
                message="模型未返回可用的结构化抽取结果",
                details={"reason": "empty_extraction"},
            )
        return categories, public_groups, content, list(statuses.values())

    categories, public_groups, content, group_status = asyncio.run(run_all())
    emit("merging", 90, "合并章节与重复对象")
    result = _build_result(
        report=report,
        template=template,
        categories=categories,
        public_groups=public_groups,
        content=content,
        warnings=warnings,
    )
    emit("verifying", 96, "校验页码与原文依据")
    extra_warnings = _verify_evidence(result, report)
    if extra_warnings:
        result.setdefault("警告", []).extend(extra_warnings)
    pages = report_parser.page_texts(report)
    page_count = max(int(report.page_count), max(pages, default=0))
    covered_pages = [
        page for page in range(1, page_count + 1)
        if str(pages.get(page) or "").strip()
    ]
    no_text_pages = [
        page for page in range(1, page_count + 1)
        if not str(pages.get(page) or "").strip()
    ]
    coverage = {
        "pageCount": page_count,
        "coveredPages": covered_pages,
        "uncoveredPages": no_text_pages,
        "noTextPages": no_text_pages,
        "ocrPages": [page.page for page in report.pages if page.ocr],
        "complete": not no_text_pages,
        "ratio": round(len(covered_pages) / max(1, page_count), 4),
    }
    if no_text_pages:
        result.setdefault("警告", []).append(
            "解析覆盖不完整：第 "
            + "、".join(str(page) for page in no_text_pages)
            + " 页无可读文本（可能需要 OCR）"
        )
    critical_entries = [
        item for item in group_status if bool(item.get("critical"))
    ]
    critical_problem = [
        item for item in critical_entries
        if str(item.get("status")) == "failed"
    ]
    if critical_problem:
        result.setdefault("警告", []).append(
            "关键抽取组缺失："
            + "、".join(
                f"{item.get('group')}（{item.get('status')}）"
                for item in critical_problem
            )
        )
    if critical_entries and all(
        str(item.get("status")) == "failed"
        for item in critical_entries
    ):
        overall = "failed"
    elif critical_problem or no_text_pages:
        overall = "partial"
    else:
        overall = "done"
    result["抽取状态"] = overall
    result["组状态"] = group_status
    result["解析覆盖"] = coverage
    from polyopus.domains.reports import risk as report_risk

    result["风险提示"] = report_risk.build_risks(result, template)
    result["缓存"] = {"hit": False, "key": cache_key}
    _store_cache_key(conn, tenant_id, run_id, cache_key)
    emit("done", 100, "抽取完成")
    return result


__all__ = ["extract_report"]
