"""P1-09: strict group JSON Schema and optional PDF OCR adapter."""

from __future__ import annotations

import asyncio
import json

import pymupdf
import pytest

from polyopus.domains.reports import extractor, parser
from polyopus.domains.reports.response_schema import validate_group_response


def test_group_schema_rejects_extra_keys_and_wrong_types() -> None:
    assert validate_group_response({
        "分组": "概述",
        "字段": [{
            "字段名": "项目名称", "值": "示例", "单位": None,
            "依据页码": [1], "依据原文": "项目名称 示例",
        }],
    }) == ()
    errors = validate_group_response({
        "分组": "概述",
        "字段": [{"字段名": "项目名称", "值": "示例", "额外": 1}],
    })
    assert any("additional property" in error for error in errors)
    assert validate_group_response({
        "分组": "概述", "字段": "not-an-array",
    })
    assert validate_group_response({"字段": []})


def test_invalid_group_response_triggers_repair_retry() -> None:
    prompts: list[str] = []

    async def call(_system: str, user: str) -> str:
        prompts.append(user)
        if len(prompts) == 1:
            return json.dumps({
                "分组": "概述",
                "字段": [{
                    "字段名": "项目名称", "值": "示例", "extra": 1,
                }],
            }, ensure_ascii=False)
        return json.dumps({
            "分组": "概述",
            "字段": [{
                "字段名": "项目名称", "值": "示例", "单位": None,
                "依据页码": [1], "依据原文": "项目名称 示例",
            }],
        }, ensure_ascii=False)

    result = asyncio.run(extractor._extract_group_text(
        call,
        group={"title": "概述", "fields": ["项目名称"]},
        chunk_text="项目名称 示例",
    ))
    assert result is not None
    assert result["字段"][0]["字段名"] == "项目名称"
    assert result["字段"][0]["值"] == "示例"
    assert len(prompts) == 2
    assert "上一次输出不是合法的完整 JSON" in prompts[1]


def test_pdf_blank_page_uses_injected_ocr_with_page_bbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "normal text page")
    document.new_page()  # scanned/blank page with no text layer
    data = document.tobytes()
    document.close()

    calls: list[int] = []

    def recognize(_image: bytes, *, page: int = 0) -> str:
        calls.append(page)
        return "OCR：阻水比 6.2%"

    monkeypatch.setattr(parser.report_ocr, "available", lambda: True)
    monkeypatch.setattr(parser.report_ocr, "recognize", recognize)
    parsed = parser.parse_report(
        data=data, filename="scan.pdf", mime="application/pdf",
    )
    assert calls == [2]
    assert parsed.pages[0].ocr is False
    assert parsed.pages[1].ocr is True
    assert "阻水比 6.2%" in parsed.pages[1].text
    block = next(
        item for item in parsed.pages[1].blocks if item.get("ocr") is True
    )
    assert block["page"] == 2
    assert block["bbox"] is not None
    restored = parser.ParsedReport.from_dict(parsed.to_dict())
    assert restored.pages[1].ocr is True
    assert "阻水比 6.2%" in restored.pages[1].text
