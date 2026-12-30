"""P1-09: long-report structure, evidence locality and conflict fidelity."""

from __future__ import annotations

import io
import json
import secrets
import time
from pathlib import Path

import pymupdf
import pytest
from docx import Document

from polyopus.domains.reports import extractor
from polyopus.domains.reports import parser as report_parser
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError


def _draw_table(page: object) -> None:
    for x1, y1, x2, y2 in [
        (72, 100, 250, 100), (72, 130, 250, 130), (72, 160, 250, 160),
        (72, 100, 72, 160), (160, 100, 160, 160), (250, 100, 250, 160),
    ]:
        page.draw_line((x1, y1), (x2, y2))  # type: ignore[attr-defined]
    page.insert_text((78, 120), "项目")  # type: ignore[attr-defined]
    page.insert_text((82, 150), "数值")  # type: ignore[attr-defined]
    page.insert_text((166, 120), "名称")  # type: ignore[attr-defined]
    page.insert_text((166, 150), "桥梁")  # type: ignore[attr-defined]


def test_long_pdf_keeps_tables_after_page_20() -> None:
    document = pymupdf.open()
    for index in range(1, 22):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {index} report body")
        if index == 21:
            _draw_table(page)
    data = document.tobytes()
    document.close()

    parsed = report_parser.parse_report(
        data=data, filename="long.pdf", mime="application/pdf",
    )
    assert parsed.page_count == 21
    assert parsed.anchor_mode == "page"
    assert parsed.pages[-1].tables
    table_blocks = [
        block for block in parsed.pages[-1].blocks
        if block.get("type") == "table"
    ]
    assert table_blocks
    table = table_blocks[0]
    assert table["tableId"] == "p21-t1"
    assert table["page"] == 21
    assert table["bbox"]
    assert table["cells"]
    assert {"row", "col", "text", "bbox"} <= set(table["cells"][0])


def test_docx_exposes_paragraph_anchors_and_table_cells() -> None:
    doc = Document()
    doc.add_heading("1.1 项目概况", level=1)
    doc.add_paragraph("项目名称 示例工程")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "数值"
    table.cell(1, 0).text = "桥梁"
    table.cell(1, 1).text = "120"
    buffer = io.BytesIO()
    doc.save(buffer)

    parsed = report_parser.parse_report(
        data=buffer.getvalue(), filename="report.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert parsed.parser == "docx"
    assert parsed.anchor_mode == "paragraph"
    blocks = parsed.pages[0].blocks
    paragraphs = [block for block in blocks if block.get("type") != "table"]
    assert any(block["type"] == "heading" for block in paragraphs)
    assert any(
        str(block.get("anchor") or "").startswith("p") for block in paragraphs
    )
    tables = [block for block in blocks if block.get("type") == "table"]
    assert tables and tables[0]["cells"]
    assert tables[0]["cells"][0]["anchor"].startswith("t1-r")


def test_field_contract_normalizes_numeric_and_preserves_conflicts() -> None:
    first = extractor._field_item({
        "字段名": "阻水比", "值": "6.20", "单位": "%",
        "依据页码": [1], "依据原文": "阻水比 6.20%", "置信度": 0.95,
    })
    second = extractor._field_item({
        "字段名": "阻水比", "值": "6.5（模型补充了很长很长的说明）", "单位": "%",
        "依据页码": [2], "依据原文": "阻水比 6.5%", "置信度": 0.4,
    })
    assert first is not None and second is not None
    assert first["value_raw"] == "6.20"
    assert first["value_normalized"] == "6.2"
    assert first["status"] == "unverified"
    merged: list[dict[str, object]] = []
    extractor._merge_fields(merged, [first])
    extractor._merge_fields(merged, [second])
    assert merged[0]["值"] == "6.20"
    assert merged[0]["存在冲突"] is True
    assert {item["值"] for item in merged[0]["冲突"]} == {
        "6.20", "6.5（模型补充了很长很长的说明）",
    }


def test_focus_context_is_not_hard_truncated() -> None:
    chunks = [
        {
            "index": index,
            "pageStart": index + 1, "pageEnd": index + 1,
            "text": f"[[PAGE {index + 1}]]\n1.1 项目概况\n" + ("内容" * 1200),
        }
        for index in range(12)
    ]
    focused = extractor._focus_chunks(chunks, {"项目概况"})
    assert len(focused) > 14_000
    assert focused.count("[[PAGE ") == 12


def test_evidence_verification_fills_structured_status_and_bbox() -> None:
    report = report_parser.ParsedReport(
        filename="evidence.txt", sha256="", mime="text/plain", size=0,
        parser="text", anchor_mode="line",
        pages=[report_parser.ParsedPage(
            page=1, text="项目名称 示例工程",
            blocks=[{
                "type": "paragraph", "page": 1, "anchor": "line1",
                "bbox": [10, 20, 100, 40], "text": "项目名称 示例工程",
            }],
        )],
    )
    field = extractor._field_item({
        "字段名": "项目名称", "值": "示例工程", "依据页码": [1],
        "依据原文": "项目名称 示例工程",
    })
    assert field is not None
    result = {
        "报告公共信息": [{"分组": "概述", "字段": [field]}],
        "大类内容": {},
    }
    extractor._verify_evidence(result, report)
    assert field["校验状态"] == "verified"
    assert field["status"] == "verified"
    assert field["bbox"] == [10.0, 20.0, 100.0, 40.0]
    assert field["anchor"] == "line1"


def test_run_budget_is_enforced_and_recorded(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "p109-budget.db")
    m.apply(conn, m.discover(Path("migrations")))
    try:
        now = int(time.time())
        conn.execute(
            "INSERT INTO report_extraction_runs"
            " (tenant_id, run_id, report_id, params_json, created_at, updated_at)"
            " VALUES ('default', 'rx_budget', 'rp_budget', ?, ?, ?)",
            (json.dumps({"budget": {"maxCalls": 1, "maxTokens": 1000}}), now, now),
        )
        conn.execute(
            "INSERT INTO usage_ledger"
            " (tenant_id, entry_id, model, source, input_tokens, output_tokens,"
            "  cost_micros, created_at, run_id)"
            " VALUES ('default', ?, 'budget-model', 'report', 10, 5, 0, ?,"
            " 'rx_budget')",
            ("us_" + secrets.token_hex(6), now),
        )
        conn.commit()
        budget = extractor._report_budget(conn, "default", "rx_budget")
        assert budget["maxCalls"] == 1
        with pytest.raises(AppError) as exc:
            extractor._check_report_budget(
                conn, "default", "rx_budget", budget,
            )
        assert exc.value.code == "REPORT_BUDGET_EXCEEDED"
        assert exc.value.details["reason"] == "maxCalls"
    finally:
        conn.close()


def test_group_checkpoint_reuses_success_and_retries_only_failed_group() -> None:
    template = {
        "id": "p109-retry",
        "name": "重试测试",
        "categories": [],
        "publicGroups": [
            {"title": "概述", "fields": ["报告名称"]},
            {"title": "阻水分析", "fields": ["阻水比"]},
        ],
        "criticalGroups": ["阻水分析"],
    }
    report = report_parser.ParsedReport(
        filename="retry.txt", sha256="sha-retry", mime="text/plain", size=0,
        parser="text", anchor_mode="line",
        pages=[report_parser.ParsedPage(
            page=1,
            text="报告名称：示例工程\n阻水比：6.2%",
            blocks=[{
                "type": "paragraph", "page": 1, "anchor": "line1",
                "text": "报告名称：示例工程", "bbox": None,
            }, {
                "type": "paragraph", "page": 1, "anchor": "line2",
                "text": "阻水比：6.2%", "bbox": None,
            }],
        )],
    )
    first_calls: list[str] = []
    checkpoints: list[dict[str, object]] = []

    def first_caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return '{"工程大类":[]}'
        if "当前分组：概述" in user:
            first_calls.append("概述")
            return json.dumps({
                "分组": "概述",
                "字段": [{
                    "字段名": "报告名称", "值": "示例工程",
                    "依据页码": [1], "依据原文": "报告名称：示例工程",
                }],
            }, ensure_ascii=False)
        if "当前分组：阻水分析" in user:
            first_calls.append("阻水分析")
            raise RuntimeError("temporary provider failure")
        return '{"分组":"其他","字段":[]}'

    first = extractor.extract_report(
        None, tenant_id="default", report=report,
        template_snapshot=template, model_caller=first_caller,
        on_checkpoint=checkpoints.append,
    )
    assert first["抽取状态"] == "failed"
    assert set(first_calls) == {"概述", "阻水分析"}
    assert checkpoints
    checkpoint = checkpoints[-1]

    second_calls: list[str] = []

    def second_caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return '{"工程大类":[]}'
        if "当前分组：概述" in user:
            second_calls.append("概述")
            raise AssertionError("the successful group must be reused")
        if "当前分组：阻水分析" in user:
            second_calls.append("阻水分析")
            return json.dumps({
                "分组": "阻水分析",
                "字段": [{
                    "字段名": "阻水比", "值": "6.2", "单位": "%",
                    "依据页码": [1], "依据原文": "阻水比：6.2%",
                }],
            }, ensure_ascii=False)
        return '{"分组":"其他","字段":[]}'

    second = extractor.extract_report(
        None, tenant_id="default", report=report,
        template_snapshot=template, model_caller=second_caller,
        checkpoint=checkpoint,
    )
    assert second_calls == ["阻水分析"]
    assert second["抽取状态"] == "done"
    public = {group["分组"]: group for group in second["报告公共信息"]}
    assert set(public) == {"概述", "阻水分析"}
    assert any(
        item.get("字段名") == "报告名称"
        for item in public["概述"].get("字段") or []
    )
    assert any(
        item.get("字段名") == "阻水比"
        for item in public["阻水分析"].get("字段") or []
    )


def test_report_cache_reuses_result_and_invalidates_on_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = report_parser.ParsedReport(
        filename="cache.txt", sha256="sha-cache", mime="text/plain", size=0,
        parser="text", anchor_mode="line",
        pages=[report_parser.ParsedPage(
            page=1, text="报告名称：缓存工程",
            blocks=[{"type": "paragraph", "page": 1, "anchor": "line1",
                     "text": "报告名称：缓存工程", "bbox": None}],
        )],
    )
    template = {
        "id": "p109-cache", "name": "缓存测试", "categories": [],
        "publicGroups": [{"title": "概述", "fields": ["报告名称"]}],
    }
    key = extractor.report_cache_key(report, template, "cache-model")
    changed_prompt = extractor.report_cache_key(
        report, template, "cache-model",
    )
    monkeypatch.setattr(extractor, "PROMPT_VERSION", "p109.2")
    assert extractor.report_cache_key(report, template, "cache-model") != key
    assert changed_prompt == key
    assert extractor.report_cache_key(report, template, "other-model") != key
    changed_template = {**template, "name": "另一个模板"}
    assert extractor.report_cache_key(report, changed_template, "cache-model") != key

    conn = m.connect(tmp_path / "p109-cache.db")
    m.apply(conn, m.discover(Path("migrations")))
    try:
        now = int(time.time())
        cached_result = {
            "报告信息": {"文件名": "old.txt"},
            "缓存": {"hit": False, "key": key},
        }
        conn.execute(
            "INSERT INTO report_extraction_runs"
            " (tenant_id, run_id, report_id, status, result_json, cache_key,"
            "  params_json, created_at, updated_at)"
            " VALUES ('default', 'rx_cached', 'rp_cache', 'done', ?, ?, '{}', ?, ?)",
            (
                json.dumps(cached_result, ensure_ascii=False), key, now, now,
            ),
        )
        conn.commit()

        def must_not_call(_system: str, _user: str) -> str:
            raise AssertionError("cache hit must not call the model")

        # Restore the production prompt version after the invalidation check.
        monkeypatch.setattr(extractor, "PROMPT_VERSION", "p109.1")
        hit = extractor.extract_report(
            conn, tenant_id="default", report=report,
            template_snapshot=template, run_id="rx_new",
            requested_model="cache-model", model_caller=must_not_call,
        )
        assert hit["缓存"]["hit"] is True
        assert hit["报告信息"]["文件名"] == "cache.txt"
    finally:
        conn.close()
