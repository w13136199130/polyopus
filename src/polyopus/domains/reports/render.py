"""Render extracted flood-impact report results to Markdown and DOCX."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any


def _field_text(item: dict[str, Any]) -> str:
    value = str(item.get("值") or "").strip()
    unit = str(item.get("单位") or "").strip()
    if unit and not value.endswith(unit):
        value = f"{value} {unit}".strip()
    pages = [int(page) for page in item.get("依据页码") or [] if isinstance(page, int)]
    if pages:
        value += "（第 " + "、".join(str(page) for page in pages) + " 页）"
    return value


def _report_title(result: dict[str, Any], fallback: str) -> str:
    for group in result.get("报告公共信息") or []:
        if not isinstance(group, dict):
            continue
        for item in group.get("字段") or []:
            if isinstance(item, dict) and str(item.get("字段名") or "") in ("报告名称", "项目名称"):
                value = str(item.get("值") or "").strip()
                if value:
                    return value
    return fallback


def _object_field_names(objects: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for obj in objects:
        for item in obj.get("字段") or []:
            name = str(item.get("字段名") or "")
            if name and name not in names:
                names.append(name)
    return names


def _object_row(obj: dict[str, Any], names: list[str]) -> list[str]:
    by_name = {
        str(item.get("字段名") or ""): _field_text(item)
        for item in obj.get("字段") or []
        if isinstance(item, dict)
    }
    return [by_name.get(name, "") for name in names]


def _render_groups_md(groups: list[dict[str, Any]], heading_level: int) -> list[str]:
    lines: list[str] = []
    hashes = "#" * heading_level
    for group in groups:
        if not isinstance(group, dict):
            continue
        lines.append(f"{hashes} {group.get('分组') or '其他'}")
        lines.append("")
        fields = [item for item in group.get("字段") or [] if isinstance(item, dict)]
        for item in fields:
            lines.append(f"- **{item.get('字段名')}**：{_field_text(item)}")
        if fields:
            lines.append("")
        objects = [item for item in group.get("对象") or [] if isinstance(item, dict)]
        if objects:
            names = _object_field_names(objects)
            if names:
                lines.append("| 对象 | " + " | ".join(names) + " |")
                lines.append("| --- | " + " | ".join("---" for _ in names) + " |")
                for index, obj in enumerate(objects, 1):
                    row = _object_row(obj, names)
                    cells = [str(index)] + [cell.replace("|", "\\|").replace("\n", " ") for cell in row]
                    lines.append("| " + " | ".join(cells) + " |")
                lines.append("")
    return lines


def _dict_field(result: dict[str, Any], key: str) -> dict[str, Any]:
    raw = result.get(key)
    return raw if isinstance(raw, dict) else {}


def render_markdown(result: dict[str, Any], *, generated_at: str | None = None) -> str:
    report_info = _dict_field(result, "报告信息")
    filename = str(report_info.get("文件名") or "报告")
    title = _report_title(result, filename)
    stamp = generated_at or datetime.now(UTC).isoformat(timespec="seconds")
    lines: list[str] = [
        f"# {title} 洪评报告提取结果",
        "",
        f"> 模板：{result.get('模板名称') or result.get('模板编号') or ''}",
        f"> 源文件：{filename}　页数：{report_info.get('页数') or ''}　生成时间：{stamp}",
        "",
        "## 一、工程大类",
        "",
    ]
    categories = [item for item in result.get("工程大类") or [] if isinstance(item, dict)]
    if not categories:
        lines.extend(["- 未识别出明确工程大类", ""])
    for item in categories:
        confidence = item.get("置信度")
        try:
            conf_text = f"{float(confidence):.0%}" if confidence is not None else ""
        except (TypeError, ValueError):
            conf_text = str(confidence or "")
        lines.append(
            f"- **{item.get('大类名称') or item.get('编码')}**（`{item.get('编码')}`"
            + (f"，置信度 {conf_text}" if conf_text else "")
            + f"）：{item.get('判定路由') or ''}"
        )
        for ev in item.get("依据") or []:
            if not isinstance(ev, dict):
                continue
            pages = "/".join(str(page) for page in ev.get("页码") or [])
            quote = str(ev.get("原文") or "").strip()
            if pages or quote:
                lines.append(f"  - 依据：第 {pages or '?'} 页 {quote}")
    lines.append("")

    lines.extend(["## 二、报告公共信息", ""])
    public_groups = [item for item in result.get("报告公共信息") or [] if isinstance(item, dict)]
    if public_groups:
        lines.extend(_render_groups_md(public_groups, 3))
    else:
        lines.extend(["- 未提取到报告公共信息", ""])

    lines.extend(["## 三、各大类提取内容", ""])
    content = _dict_field(result, "大类内容")
    if not content:
        lines.extend(["- 未提取到大类专项内容", ""])
    else:
        for item in categories:
            code = str(item.get("编码") or "")
            groups = [group for group in content.get(code) or [] if isinstance(group, dict)]
            if not groups:
                continue
            lines.append(f"### {item.get('大类名称') or code}（{code}）")
            lines.append("")
            lines.extend(_render_groups_md(groups, 4))
    lines.extend(["## 四、风险提示", ""])
    risks = [item for item in result.get("风险提示") or [] if isinstance(item, dict)]
    if not risks:
        lines.extend(["- 暂未发现可规则判定的明确风险项", ""])
    else:
        for item in risks:
            pages = "/".join(str(page) for page in item.get("依据页码") or [])
            suffix = f"（第 {pages} 页）" if pages else ""
            lines.append(f"- {item.get('内容')}{suffix}")
        lines.append("")
    warnings = [str(item) for item in result.get("警告") or [] if str(item).strip()]
    if warnings:
        lines.extend(["## 五、提取说明", ""])
        for warning in warnings[:30]:
            lines.append(f"- {warning}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_docx(result: dict[str, Any], *, generated_at: str | None = None) -> bytes:
    from docx import Document
    from docx.oxml.ns import qn

    document = Document()
    style = document.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    report_info = _dict_field(result, "报告信息")
    filename = str(report_info.get("文件名") or "报告")
    title = _report_title(result, filename)
    stamp = generated_at or datetime.now(UTC).isoformat(timespec="seconds")
    document.add_heading(f"{title} 洪评报告提取结果", level=0)
    document.add_paragraph(
        f"模板：{result.get('模板名称') or result.get('模板编号') or ''}\n"
        f"源文件：{filename}　页数：{report_info.get('页数') or ''}　生成时间：{stamp}"
    )
    document.add_heading("一、工程大类", level=1)
    categories = [item for item in result.get("工程大类") or [] if isinstance(item, dict)]
    if not categories:
        document.add_paragraph("未识别出明确工程大类")
    for item in categories:
        document.add_paragraph(
            f"{item.get('大类名称') or item.get('编码')}（{item.get('编码')}）"
            f" - {item.get('判定路由') or ''}",
            style="List Bullet",
        )
        for ev in item.get("依据") or []:
            if not isinstance(ev, dict):
                continue
            pages = "/".join(str(page) for page in ev.get("页码") or [])
            document.add_paragraph(
                f"依据：第 {pages or '?'} 页 {ev.get('原文') or ''}",
                style="List Bullet 2",
            )
    document.add_heading("二、报告公共信息", level=1)
    _add_groups_docx(document, [g for g in result.get("报告公共信息") or [] if isinstance(g, dict)], 3)
    document.add_heading("三、各大类提取内容", level=1)
    content = _dict_field(result, "大类内容")
    if not content:
        document.add_paragraph("未提取到大类专项内容")
    for item in categories:
        code = str(item.get("编码") or "")
        groups = [group for group in content.get(code) or [] if isinstance(group, dict)]
        if not groups:
            continue
        document.add_heading(f"{item.get('大类名称') or code}（{code}）", level=2)
        _add_groups_docx(document, groups, 3)
    document.add_heading("四、风险提示", level=1)
    risks = [item for item in result.get("风险提示") or [] if isinstance(item, dict)]
    if not risks:
        document.add_paragraph("暂未发现可规则判定的明确风险项")
    for item in risks:
        pages = "/".join(str(page) for page in item.get("依据页码") or [])
        suffix = f"（第 {pages} 页）" if pages else ""
        document.add_paragraph(f"{item.get('内容')}{suffix}", style="List Bullet")
    warnings = [str(item) for item in result.get("警告") or [] if str(item).strip()]
    if warnings:
        document.add_heading("五、提取说明", level=1)
        for warning in warnings[:30]:
            document.add_paragraph(warning, style="List Bullet")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _add_groups_docx(document: Any, groups: list[dict[str, Any]], level: int) -> None:
    if not groups:
        document.add_paragraph("未提取到相关字段")
        return
    for group in groups:
        document.add_heading(str(group.get("分组") or "其他"), level=level)
        for item in group.get("字段") or []:
            if not isinstance(item, dict):
                continue
            document.add_paragraph(
                f"{item.get('字段名')}：{_field_text(item)}",
                style="List Bullet",
            )
        objects = [item for item in group.get("对象") or [] if isinstance(item, dict)]
        if not objects:
            continue
        names = _object_field_names(objects)
        table = document.add_table(rows=1, cols=len(names) + 1)
        table.style = "Table Grid"
        table.rows[0].cells[0].text = "对象"
        for index, name in enumerate(names, 1):
            table.rows[0].cells[index].text = name
        for row_index, obj in enumerate(objects, 1):
            cells = table.add_row().cells
            cells[0].text = str(row_index)
            for col_index, value in enumerate(_object_row(obj, names), 1):
                cells[col_index].text = value


__all__ = ["render_docx", "render_markdown"]
