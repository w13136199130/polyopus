"""Deterministic risk hints for extracted flood-impact report fields."""

from __future__ import annotations

import re
from typing import Any

_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_NEGATIVE = ("否", "不满足", "未满足", "未实现", "未提出", "未设置", "不符合", "以上", "超过")
_YES = ("是", "满足", "已实现", "符合")


def _number(item: dict[str, Any]) -> float | None:
    value = str(item.get("值") or "").strip()
    match = _NUM.search(value.replace(",", ""))
    if not match:
        return None
    try:
        number = float(match.group(0))
    except ValueError:
        return None
    unit = str(item.get("单位") or "")
    name = str(item.get("字段名") or "")
    if "%" in value or "%" in unit or "％" in unit or "％" in value:
        return number
    if "比" in name and 0 < number <= 1:
        return number * 100.0
    return number


def _evidence(item: dict[str, Any]) -> tuple[list[int], str]:
    pages = [int(page) for page in item.get("依据页码") or [] if isinstance(page, int)]
    return pages, str(item.get("依据原文") or "")


def _risk(
    content: str,
    item: dict[str, Any],
    *,
    rule: str,
    actual: Any = None,
    limit: Any = None,
) -> dict[str, Any]:
    pages, quote = _evidence(item)
    return {
        "类型": "风险提示",
        "内容": content,
        "规则": rule,
        "实际值": actual,
        "限值": limit,
        "依据页码": pages,
        "依据原文": quote,
    }


def _iter_fields(result: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    out: list[tuple[str, str, dict[str, Any]]] = []
    for group in result.get("报告公共信息") or []:
        if not isinstance(group, dict):
            continue
        title = str(group.get("分组") or "")
        for item in group.get("字段") or []:
            if isinstance(item, dict):
                out.append(("", title, item))
        for obj in group.get("对象") or []:
            if not isinstance(obj, dict):
                continue
            for item in obj.get("字段") or []:
                if isinstance(item, dict):
                    out.append(("", title, item))
    content = result.get("大类内容")
    if isinstance(content, dict):
        for code, groups in content.items():
            for group in groups or []:
                if not isinstance(group, dict):
                    continue
                title = str(group.get("分组") or "")
                for item in group.get("字段") or []:
                    if isinstance(item, dict):
                        out.append((str(code), title, item))
                for obj in group.get("对象") or []:
                    if not isinstance(obj, dict):
                        continue
                    for item in obj.get("字段") or []:
                        if isinstance(item, dict):
                            out.append((str(code), title, item))
    # Deterministic risk conclusions may only use verified report fields.
    # unverified/conflict values remain visible in the result for review.
    usable = {
        "verified", "accepted", "corrected", "resolved",
    }
    return [
        entry for entry in out
        if str(
            entry[2].get("status") or entry[2].get("校验状态") or "",
        ) in usable
    ]


def _is_negative(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    return any(word in text for word in _NEGATIVE) and not any(
        text == word for word in _YES
    )


def _find_field(
    fields: list[tuple[str, str, dict[str, Any]]],
    *,
    code: str | None = None,
    names: tuple[str, ...] = (),
    contains: str = "",
) -> dict[str, Any] | None:
    for field_code, _group, item in fields:
        if code is not None and field_code != code:
            continue
        name = str(item.get("字段名") or "")
        if names and name not in names:
            continue
        if contains and contains not in name:
            continue
        return item
    return None


def build_risks(result: dict[str, Any], template: dict[str, Any]) -> list[dict[str, Any]]:
    del template
    risks: list[dict[str, Any]] = []
    fields = _iter_fields(result)
    seen: set[tuple[str, tuple[int, ...], str]] = set()

    def add(content: str, item: dict[str, Any], **kwargs: Any) -> None:
        risk = _risk(content, item, **kwargs)
        key = (
            str(risk["内容"]),
            tuple(risk.get("依据页码") or []),
            str(risk.get("依据原文") or ""),
        )
        if key not in seen:
            seen.add(key)
            risks.append(risk)

    for code, _group, item in fields:
        name = str(item.get("字段名") or "")
        value = str(item.get("值") or "").strip()
        if "阻水比" in name and "是否" not in name and "满足" not in name:
            number = _number(item)
            limit_item = _find_field(fields, code=code, names=("规范限值",))
            limit_num = _number(limit_item) if limit_item is not None else None
            default_limit = (
                5.0 if code == "CROSS_RIVER_BRIDGE"
                else 2.0 if code == "RIVERSIDE_EMBANKMENT"
                else None
            )
            limit = limit_num if limit_num is not None else default_limit
            if number is not None and limit is not None and number > limit:
                label = (
                    "桥梁" if code == "CROSS_RIVER_BRIDGE"
                    else "临河工程" if code == "RIVERSIDE_EMBANKMENT"
                    else "工程"
                )
                source = "报告明示限值" if limit_num is not None else "一般控制值"
                add(
                    f"{label}{name}为 {number:g}%，超过{source} {limit:g}%，应进行专门论证",
                    item,
                    rule="blockage_ratio",
                    actual=number,
                    limit=limit,
                )
        if "桥墩轴线与主流方向夹角" in name:
            number = _number(item)
            if number is not None and number > 5:
                add(
                    f"桥墩轴线与主流方向夹角为 {number:g}°，大于一般控制值 5°",
                    item,
                    rule="pier_angle",
                    actual=number,
                    limit=5.0,
                )
        if "梁底是否满足防洪要求" in name and _is_negative(value):
            add("报告显示梁底标高不满足防洪要求，应复核梁底高程", item, rule="beam_clearance")
        if "主河槽是否一跨跨越" in name and _is_negative(value):
            add("主河槽未实现一跨跨越，应关注阻水与冲刷影响", item, rule="main_channel_span")
        if name in ("单桥阻水比是否满足", "是否满足规范") and _is_negative(value):
            add(f"{name}为“{value}”，应复核阻水或防洪影响", item, rule="standards_compliance")
        if name == "承台顶高程":
            bed = _find_field(fields, code=code, names=("规划河底高程",))
            if bed is not None:
                deck_num = _number(item)
                bed_num = _number(bed)
                if deck_num is not None and bed_num is not None and deck_num > bed_num:
                    add(
                        f"承台顶高程 {deck_num:g} 高于规划河底高程 {bed_num:g}",
                        item,
                        rule="pile_cap_elevation",
                        actual=deck_num,
                        limit=bed_num,
                    )
        if "是否实现占补平衡" in name or "占补平衡是否满足" in name:
            if _is_negative(value):
                add("报告显示占补平衡未满足要求，应补充补偿措施", item, rule="water_area_balance")
        if "是否实现等效补偿容积" in name and _is_negative(value):
            add("报告显示未实现等效补偿容积", item, rule="equivalent_compensation")
        if "是否跨汛期施工" in name and any(word in value for word in _YES):
            has_plan = any(
                ("度汛方案" in str(other.get("字段名") or ""))
                and str(other.get("值") or "").strip()
                for _c, _g, other in fields
            )
            if not has_plan:
                add(
                    "工程存在跨汛期施工，但未提取到明确的度汛方案",
                    item,
                    rule="flood_season_construction",
                )
        if "是否破堤施工" in name and any(word in value for word in _YES):
            recovery = _find_field(fields, code=code, contains="破堤复堤")
            if recovery is None or _is_negative(str(recovery.get("值") or "")):
                add(
                    "工程涉及破堤施工，但未提取到明确的破堤复堤标准与时限",
                    item,
                    rule="dike_breach_restoration",
                )
        if "与规划河底/最大冲刷线关系" in name and _is_negative(value):
            add("穿越工程与规划河底/最大冲刷线关系不满足要求，请复核埋深", item, rule="crossing_depth")
        if name in ("是否削弱堤身断面", "是否削弱堤身设计断面") and any(
            word in value for word in _YES
        ):
            add(f"报告显示{name}为“{value}”，应关注堤防安全影响", item, rule="dike_section")

    # Water-area occupation without any compensation measure.
    has_compensation = any(
        str(item.get("字段名") or "") in ("补偿方式", "补偿措施", "补偿水域面积", "补偿水域容积")
        and str(item.get("值") or "").strip()
        for _c, _g, item in fields
    )
    if not has_compensation:
        for _code, _group, item in fields:
            name = str(item.get("字段名") or "")
            if name in ("占用水域面积", "占用水域容积", "占用蓄滞洪面积", "占用蓄滞洪容积"):
                number = _number(item)
                if number is not None and number > 0:
                    add(
                        f"报告存在{name}（{number:g}），但未提取到补偿措施",
                        item,
                        rule="occupation_compensation",
                    )
                    break
    return risks


__all__ = ["build_risks"]
