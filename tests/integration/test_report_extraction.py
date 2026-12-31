"""Flood-impact report library upload, extraction job and output downloads."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.reports import extractor
from polyopus.domains.reports import parser as report_parser
from polyopus.domains.reports import service as report_service
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.jobs import JobRuntime
from polyopus.workers.jobs_loop import register_builtin_handlers

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"

SAMPLE = """六横高速梅山出口盐田大道互通工程防洪评价报告
本工程为跨河桥梁工程，桥梁名称梅山大桥，中心桩号 K1+200，桥梁全长 120m，
桥面宽度 24m，设计洪水位 3.5m，梁底标高 8.2m，阻水比 6.2%。
桥墩轴线与主流方向夹角 8 度。主河槽未实现一跨跨越。
"""

FAKE_MODEL_RESPONSE = {
    "工程大类": [{
        "编码": "CROSS_RIVER_BRIDGE",
        "置信度": 0.96,
        "依据": [{"页码": 1, "原文": "跨河桥梁工程"}],
    }],
    "报告公共信息": [{
        "分组": "概述",
        "字段": [{
            "字段名": "报告名称",
            "值": "六横高速梅山出口盐田大道互通工程防洪评价报告",
            "单位": None,
            "依据页码": [1],
            "依据原文": "防洪评价报告",
        }],
    }],
    "大类内容": {
        "CROSS_RIVER_BRIDGE": [
            {
                "分组": "桥梁涉河参数",
                "对象": [{
                    "字段": [
                        {"字段名": "桥梁名称", "值": "梅山大桥", "单位": None,
                         "依据页码": [1], "依据原文": "桥梁名称梅山大桥"},
                        {"字段名": "中心桩号", "值": "K1+200", "单位": None,
                         "依据页码": [1], "依据原文": "中心桩号 K1+200"},
                    ],
                }],
            },
            {
                "分组": "桥墩参数",
                "对象": [{
                    "字段": [
                        {"字段名": "桥墩轴线与主流方向夹角", "值": "8", "单位": "°",
                         "依据页码": [1], "依据原文": "夹角 8 度"},
                    ],
                }],
            },
            {
                "分组": "阻水分析",
                "字段": [
                    {"字段名": "阻水比", "值": "6.2", "单位": "%",
                     "依据页码": [1], "依据原文": "阻水比 6.2%"},
                ],
            },
        ],
    },
}


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, Settings, TestClient]]:
    db = tmp_path / "reports.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db,
        secret_key="s",
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        })
        assert response.status_code == 200, response.text
        yield db, settings, client


def test_report_upload_extract_job_and_download(
    env: tuple[Path, Settings, TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, settings, client = env
    uploaded = client.post(
        "/api/v1/reports/documents",
        files={"file": ("六横梅山洪评报告.md", SAMPLE.encode(), "text/markdown")},
    )
    assert uploaded.status_code == 201, uploaded.text
    report = uploaded.json()
    assert report["filename"] == "六横梅山洪评报告.md"
    assert report["reportId"].startswith("rp_")
    report_id = report["reportId"]

    started = client.post(
        f"/api/v1/reports/documents/{report_id}/extractions",
        json={"templateId": "flood_impact_v1"},
    )
    assert started.status_code == 202, started.text
    run = started.json()
    assert run["status"] == "queued"
    run_id = run["runId"]

    original = extractor.extract_report

    def fake_caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return json.dumps({
                "工程大类": FAKE_MODEL_RESPONSE["工程大类"],
            }, ensure_ascii=False)
        if "当前分组：概述" in user:
            return json.dumps({
                "分组": "概述",
                "字段": FAKE_MODEL_RESPONSE["报告公共信息"][0]["字段"],
            }, ensure_ascii=False)
        if "当前分组：桥梁涉河参数" in user:
            return json.dumps({
                "分组": "桥梁涉河参数",
                "对象": FAKE_MODEL_RESPONSE["大类内容"]["CROSS_RIVER_BRIDGE"][0]["对象"],
            }, ensure_ascii=False)
        if "当前分组：桥墩参数" in user:
            return json.dumps({
                "分组": "桥墩参数",
                "对象": FAKE_MODEL_RESPONSE["大类内容"]["CROSS_RIVER_BRIDGE"][1]["对象"],
            }, ensure_ascii=False)
        if "当前分组：阻水分析" in user:
            return json.dumps({
                "分组": "阻水分析",
                "字段": FAKE_MODEL_RESPONSE["大类内容"]["CROSS_RIVER_BRIDGE"][2]["字段"],
            }, ensure_ascii=False)
        return json.dumps({"分组": "其他", "字段": []}, ensure_ascii=False)

    def patched_extract(conn: object, **kwargs: object) -> dict[str, object]:
        kwargs["model_caller"] = fake_caller
        return original(conn, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(extractor, "extract_report", patched_extract)
    monkeypatch.setattr("polyopus.config.load_settings", lambda: settings)
    conn = m.connect(db)
    try:
        runtime = register_builtin_handlers(JobRuntime(conn, owner="report-test"))
        outcome = runtime.run_one(queue="report.extract")
        assert outcome == "done"
    finally:
        conn.close()

    detail = client.get(f"/api/v1/reports/extractions/{run_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "done"
    assert body["progress"] == 100
    assert {item["format"] for item in body["files"]} == {"md", "docx", "json"}

    result = client.get(f"/api/v1/reports/extractions/{run_id}/result")
    assert result.status_code == 200
    payload = result.json()
    assert payload["工程大类"][0]["编码"] == "CROSS_RIVER_BRIDGE"
    assert len(payload["风险提示"]) == 2

    markdown = client.get(
        f"/api/v1/reports/extractions/{run_id}/download", params={"format": "md"},
    )
    assert markdown.status_code == 200
    assert "梅山大桥" in markdown.text
    assert "风险提示" in markdown.text

    docx = client.get(
        f"/api/v1/reports/extractions/{run_id}/download", params={"format": "docx"},
    )
    assert docx.status_code == 200
    assert docx.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
        assert "word/document.xml" in archive.namelist()

    json_file = client.get(
        f"/api/v1/reports/extractions/{run_id}/download", params={"format": "json"},
    )
    assert json_file.status_code == 200
    assert json.loads(json_file.text)["工程大类"][0]["编码"] == "CROSS_RIVER_BRIDGE"


def test_report_upload_rejects_unsupported_type(
    env: tuple[Path, Settings, TestClient],
) -> None:
    _db, _settings, client = env
    response = client.post(
        "/api/v1/reports/documents",
        files={"file": ("run.exe", b"MZ", "application/octet-stream")},
    )
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "KB_UNSUPPORTED_TYPE"


def test_report_parser_preserves_page_count(tmp_path: Path) -> None:
    import pymupdf

    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Bridge report page one")
    page2 = document.new_page()
    page2.insert_text((72, 72), "Second page")
    data = document.tobytes()
    document.close()
    parsed = report_parser.parse_report(
        data=data, filename="sample.pdf", mime="application/pdf",
    )
    assert parsed.page_count == 2
    assert "Bridge report" in parsed.pages[0].text
    assert "Second page" in parsed.pages[1].text


def test_report_template_is_versioned() -> None:
    from polyopus.domains.reports import template

    loaded = template.load_template("flood_impact_v1")
    codes = {item["code"] for item in loaded["categories"]}
    assert codes == {
        "CROSS_RIVER_BRIDGE",
        "THROUGH_RIVER_EMBANKMENT",
        "RIVERSIDE_EMBANKMENT",
        "FLOOD_DETENTION_AREA",
    }
    assert "EMBANKMENT_RELATED" in loaded["forbiddenCodes"]

def test_report_library_is_scoped_to_each_user(
    env: tuple[Path, Settings, TestClient], tmp_path: Path,
) -> None:
    db, settings, _client = env
    source = tmp_path / "single.txt"
    source.write_text(SAMPLE, encoding="utf-8")
    conn = m.connect(db)
    try:
        first = report_service.upload_report(
            conn,
            tenant_id="default",
            user_id="user_a",
            filename="报告A.md",
            mime="text/markdown",
            source_path=source,
            data_dir=settings.data_dir,
            settings=settings,
        )
        second = report_service.upload_report(
            conn,
            tenant_id="default",
            user_id="user_b",
            filename="报告B.md",
            mime="text/markdown",
            source_path=source,
            data_dir=settings.data_dir,
            settings=settings,
        )
        list_a = report_service.list_reports(
            conn, tenant_id="default", user_id="user_a",
        )
        assert [item["reportId"] for item in list_a] == [first["reportId"]]
        assert report_service.get_report(
            conn, tenant_id="default", report_id=first["reportId"], user_id="user_a",
        )["filename"] == "报告A.md"
        with pytest.raises(Exception) as blocked:
            report_service.get_report(
                conn, tenant_id="default", report_id=second["reportId"],
                user_id="user_a",
            )
        assert getattr(blocked.value, "code", "") == "NOT_FOUND"
    finally:
        conn.close()

def test_extract_retries_malformed_group_json() -> None:
    sample = (
        "跨河桥梁工程\n桥梁名称梅山大桥，中心桩号 K1+200，桥梁全长 120m，"
        "阻水比 6.2%。"
    )
    report = report_parser.parse_report(
        data=sample.encode(), filename="retry.md", mime="text/markdown",
    )
    calls = {"bridge": 0}

    def caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return json.dumps({
                "工程大类": [{
                    "编码": "CROSS_RIVER_BRIDGE",
                    "置信度": 0.9,
                    "依据": [{"页码": 1, "原文": "跨河桥梁工程"}],
                }],
            }, ensure_ascii=False)
        if "当前分组：桥梁涉河参数" in user:
            calls["bridge"] += 1
            if calls["bridge"] == 1:
                return "不是 JSON"
            return json.dumps({
                "分组": "桥梁涉河参数",
                "对象": [{
                    "字段": [{
                        "字段名": "桥梁名称", "值": "梅山大桥", "单位": None,
                        "依据页码": [1], "依据原文": "桥梁名称梅山大桥",
                    }],
                }],
            }, ensure_ascii=False)
        return json.dumps({"分组": "其他", "字段": []}, ensure_ascii=False)

    result = extractor.extract_report(
        None, tenant_id="default", report=report, model_caller=caller,
    )
    assert calls["bridge"] >= 2
    groups = result["大类内容"]["CROSS_RIVER_BRIDGE"]
    bridge = next(group for group in groups if group["分组"] == "桥梁涉河参数")
    assert bridge["对象"][0]["字段"][0]["字段名"] == "桥梁名称"

def test_group_merge_dedupes_fields_and_merges_partial_objects() -> None:
    template_group = {
        "title": "桥梁涉河参数",
        "fields": ["桥梁名称", "中心桩号", "桥梁全长"],
        "repeat": "桥梁",
        "objectKeys": ["桥梁名称", "中心桩号"],
    }
    target: list[dict[str, object]] = []
    extractor._merge_groups(
        target,
        [{
            "分组": "桥梁涉河参数",
            "对象": [{"字段": [{"字段名": "桥梁名称", "值": "梅山大桥"}]}],
        }],
        [template_group],
    )
    extractor._merge_groups(
        target,
        [{
            "分组": "桥梁涉河参数",
            "字段": [
                {"字段名": "备注", "值": "a"},
                {"字段名": "备注", "值": "a"},
            ],
            "对象": [{
                "字段": [
                    {"字段名": "桥梁名称", "值": "梅山大桥"},
                    {"字段名": "中心桩号", "值": "K1+200"},
                ],
            }],
        }],
        [template_group],
    )
    assert len(target) == 1
    group = target[0]
    assert len(list(group.get("对象") or [])) == 1  # type: ignore[arg-type]
    obj_fields = list((list(group.get("对象") or [])[0] or {}).get("字段") or [])  # type: ignore[union-attr]
    assert {item["字段名"] for item in obj_fields} == {"桥梁名称", "中心桩号"}

def test_chat_upload_detects_report_and_waits_for_explicit_extraction(
    env: tuple[Path, Settings, TestClient],
) -> None:
    _db, _settings, client = env
    thread = client.post("/api/v1/threads", json={"title": "洪评聊天"}).json()
    thread_id = thread["threadId"]
    response = client.post(
        "/api/v1/attachments",
        files={"file": ("六横梅山洪评报告.md", SAMPLE.encode(), "text/markdown")},
        data={"threadId": thread_id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("reportId", "").startswith("rp_")
    assert not body.get("reportRunId")
    assert body.get("reportStatus") == "detected"
    assert body.get("workspacePath", "").startswith("uploads/")

    tree = client.get("/api/v1/workspace/tree", params={"scope": "user"}).json()
    uploads = next(
        item for item in tree["items"] if item["name"] == "uploads"
    )
    assert any(
        body["workspacePath"] == child["path"] for child in uploads["children"]
    )
    reports = client.get("/api/v1/reports/documents").json()["items"]
    assert any(item["reportId"] == body["reportId"] for item in reports)
    runs = client.get("/api/v1/reports/extractions").json()["items"]
    assert runs == []

    started = client.post(
        f"/api/v1/reports/documents/{body['reportId']}/extractions",
        json={"templateId": "flood_impact_v1"},
    )
    assert started.status_code == 202, started.text
    run_id = started.json()["runId"]
    assert run_id.startswith("rx_")
    runs_after = client.get("/api/v1/reports/extractions").json()["items"]
    assert any(item["runId"] == run_id for item in runs_after)


def test_report_attachment_context_leaves_tool_choice_to_user_intent() -> None:
    from polyopus.domains.conversations import attachments as attachment_views

    pending = attachment_views.render_content(
        "先保存，不要提取",
        [{
            "type": "file", "attachmentId": "af_1", "name": "洪评报告.md",
            "mime": "text/markdown", "reportId": "rp_1",
        }],
    )
    assert "reportId=rp_1" in pending
    assert "请按用户意图决定是否调用 report.extract" in pending
    assert "仅保存或讨论其他问题时不要启动提取" in pending

    started = attachment_views.render_content(
        "查看进度",
        [{
            "type": "file", "attachmentId": "af_1", "name": "洪评报告.md",
            "mime": "text/markdown", "reportId": "rp_1",
            "reportRunId": "rx_1",
        }],
    )
    assert "reportRunId=rx_1" in started
    assert "调用 report.result" in started


def test_report_tools_resolve_attachment_run(
    env: tuple[Path, Settings, TestClient], tmp_path: Path,
) -> None:
    from polyopus.kernel.tools import dispatch

    db, _settings, client = env
    me = client.get("/api/v1/auth/me").json()["user"]
    thread = client.post("/api/v1/threads", json={"title": "工具测试"}).json()
    uploaded = client.post(
        "/api/v1/attachments",
        files={"file": ("洪评报告.md", SAMPLE.encode(), "text/markdown")},
        data={"threadId": thread["threadId"]},
    ).json()
    started = client.post(
        f"/api/v1/reports/documents/{uploaded['reportId']}/extractions",
        json={"templateId": "flood_impact_v1"},
    )
    assert started.status_code == 202, started.text
    uploaded["reportRunId"] = started.json()["runId"]
    conn = m.connect(db)
    try:
        result = dispatch(
            "report.result",
            tmp_path,
            json.dumps({"attachmentId": uploaded["attachmentId"]}),
            conn=conn,
            tenant_id="default",
            user_id=me["userId"],
        )
        assert result.output["runId"] == uploaded["reportRunId"]
        assert result.output["status"] == "queued"
        again = dispatch(
            "report.extract",
            tmp_path,
            json.dumps({"attachmentId": uploaded["attachmentId"]}),
            conn=conn,
            tenant_id="default",
            user_id=me["userId"],
        )
        assert again.output["runId"] == uploaded["reportRunId"]
    finally:
        conn.close()
