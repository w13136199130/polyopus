"""P0-07: flood-impact report safety, evidence and failure semantics."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.snapshot import load_snapshot
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity import admin as identity_admin
from polyopus.domains.reports import extractor
from polyopus.domains.reports import parser as report_parser
from polyopus.domains.reports import service as report_service
from polyopus.domains.reports import template as report_template
from polyopus.domains.usage import quota
from polyopus.domains.usage import service as usage_service
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import POLICY_SPECS, dispatch
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import JobRuntime
from polyopus.workers import jobs_loop
from polyopus.workers.tool_runtime import _runtime_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
SAMPLE = """六横高速梅山出口盐田大道互通工程防洪评价报告
本工程为跨河桥梁工程，桥梁名称梅山大桥，中心桩号 K1+200，桥梁全长 120m，
桥面宽度 24m，设计洪水位 3.5m，梁底标高 8.2m，阻水比 6.2%。
桥墩轴线与主流方向夹角 8 度。主河槽未实现一跨跨越。
"""


def _db(tmp_path: Path) -> tuple[Settings, Path]:
    db = tmp_path / "p007.db"
    data_dir = tmp_path / "data"
    workspace = tmp_path / "ws"
    settings = Settings(
        db_path=db, secret_key="s", data_dir=data_dir,
        workspace_dir=workspace, access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    return settings, db


@pytest.fixture()
def api_env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, Settings]]:
    settings, db = _db(tmp_path)
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"},
        )
        assert login.status_code == 200, login.text
        yield client, db, settings


def _upload_sample(
    client: TestClient, thread_id: str, *, auto: bool = False,
    mode: str = "act",
) -> dict[str, Any]:
    data = {"threadId": thread_id}
    if auto:
        data["autoExtract"] = "true"
        data["mode"] = mode
    response = client.post(
        "/api/v1/attachments",
        files={"file": ("洪评报告.md", SAMPLE.encode(), "text/markdown")},
        data=data,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _expert_thread(
    conn: Any, settings: Settings, admin_id: str,
) -> tuple[str, str]:
    Path(settings.workspace_dir).mkdir(parents=True, exist_ok=True)
    created = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin_id, name="洪评专家",
        model="fake", system_prompt="报告专家。",
        workspace_root=Path(settings.workspace_dir),
    )
    agent_id = str(created["agentId"])
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=admin_id,
        workspace_root=Path(settings.workspace_dir),
    )
    thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id=admin_id, title="洪评会话",
        agent_id=agent_id,
    )
    return agent_id, thread.thread_id


def test_auto_report_extract_is_opt_in_and_respects_capability_and_tool_switch(
    api_env: tuple[TestClient, Path, Settings],
) -> None:
    client, db, settings = api_env
    me = client.get("/api/v1/auth/me").json()["user"]
    conn = m.connect(db)
    try:
        agent_id, thread_id = _expert_thread(conn, settings, me["userId"])
        default = _upload_sample(client, thread_id)
        assert default["reportId"].startswith("rp_")
        assert not default.get("reportRunId")
        assert default["reportStatus"] == "detected"
        assert conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE queue = 'report.extract'",
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM report_extraction_runs",
        ).fetchone()[0] == 0

        explicit = _upload_sample(client, thread_id, auto=True, mode="act")
        assert explicit["reportRunId"].startswith("rx_")
        assert explicit["reportStatus"] == "queued"
        assert conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE queue = 'report.extract'",
        ).fetchone()[0] == 1
        thread_row = conn.execute(
            "SELECT agent_version_id FROM threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        snapshot = load_snapshot(
            conn, tenant_id=TENANT, thread_id=thread_id,
            enabled=settings.capability_snapshot_read,
            version_id=str(thread_row["agent_version_id"]),
        )
        runtime_tools = _runtime_tools(
            conn, tenant_id=TENANT, workspace=Path(settings.workspace_dir),
            agent_id=agent_id, session={}, allowed_tools=snapshot.tools,
            allowed_subagents=snapshot.subagents,
            subagent_specs=snapshot.subagent_specs,
            allowed_skills=frozenset(),
        )
        assert "report.extract" in runtime_tools
        policy = POLICY_SPECS["report.extract"]
        assert policy.risk == "high" and policy.side_effects is True

        conn.execute(
            "UPDATE tool_settings SET enabled = 0"
            " WHERE tenant_id = ? AND agent_id = ? AND tool_key = ?",
            (TENANT, agent_id, "report.extract"),
        )
        conn.commit()
        blocked = _upload_sample(client, thread_id, auto=True, mode="act")
        assert not blocked.get("reportRunId")
        assert blocked["reportStatus"] == "blocked_by_tool_switch"
        assert conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE queue = 'report.extract'",
        ).fetchone()[0] == 1
        disabled_tools = _runtime_tools(
            conn, tenant_id=TENANT, workspace=Path(settings.workspace_dir),
            agent_id=agent_id, session={}, allowed_tools=snapshot.tools,
            allowed_subagents=snapshot.subagents,
            subagent_specs=snapshot.subagent_specs,
            allowed_skills=frozenset(),
        )
        assert "report.extract" not in disabled_tools

        auditor = identity_admin.create_user(
            conn, tenant_id=TENANT, username="report_auditor",
            display_name="Auditor", password="auditor-pass",
            roles=["auditor"], by=me["userId"],
        )
        assert auditor["userId"]
    finally:
        conn.close()
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "report_auditor", "password": "auditor-pass"},
    )
    assert login.status_code == 200, login.text
    denied_start = client.post(
        f"/api/v1/reports/documents/{default['reportId']}/extractions",
        json={"templateId": "flood_impact_v1"},
    )
    assert denied_start.status_code == 403
    denied_upload = client.post(
        "/api/v1/reports/documents",
        files={"file": ("洪评报告.md", SAMPLE.encode(), "text/markdown")},
    )
    assert denied_upload.status_code == 403


def test_report_run_freezes_model_provider_template_params_and_audits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, db = _db(tmp_path)
    conn = m.connect(db)
    try:
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="u", title="报告模型策略",
        )
        conversations.update_thread(
            conn, tenant_id=TENANT, owner_id="u",
            thread_id=thread.thread_id, settings={"model": "session-report-model"},
        )
        source = tmp_path / "report.md"
        source.write_text(SAMPLE, encoding="utf-8")
        uploaded = report_service.upload_report(
            conn, tenant_id=TENANT, user_id="u", filename="report.md",
            mime="text/markdown", source_path=source,
            data_dir=settings.data_dir, settings=settings,
            thread_id=thread.thread_id,
        )
        report_id = str(uploaded["reportId"])
        run = report_service.create_extraction(
            conn, tenant_id=TENANT, report_id=report_id, user_id="u",
        )
        row = conn.execute(
            "SELECT * FROM report_extraction_runs WHERE run_id = ?",
            (run["runId"],),
        ).fetchone()
        assert row is not None
        assert row["provider"] == "fake"
        assert row["model"] == "session-report-model"
        assert row["requested_model"] == "session-report-model"
        params = json.loads(str(row["params_json"]))
        assert params["templateId"] == report_template.TEMPLATE_ID
        assert params["template"]["id"] == report_template.TEMPLATE_ID
        assert params["templateHash"]
        assert params["sessionModel"] == "session-report-model"
        audit = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = ?"
            " AND resource_id = ?",
            ("report.extract.submit", report_id),
        ).fetchone()
        assert audit is not None and int(audit[0]) >= 1
        assert run["provider"] == "fake"
        assert run["model"] == "session-report-model"
        assert run["params"]["templateId"] == report_template.TEMPLATE_ID

        conn.execute(
            "UPDATE report_extraction_runs SET status = 'done'"
            " WHERE run_id = ?", (run["runId"],),
        )
        conn.commit()
        forced = report_service.create_extraction(
            conn, tenant_id=TENANT, report_id=report_id, user_id="u",
            model_hint="hint-model", force=True,
        )
        forced_row = conn.execute(
            "SELECT provider, model, requested_model FROM report_extraction_runs"
            " WHERE run_id = ?", (forced["runId"],),
        ).fetchone()
        assert forced_row is not None
        assert forced_row["provider"] == "fake"
        assert forced_row["model"] == "hint-model"
        assert forced_row["requested_model"] == "hint-model"
        assert conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = ? AND resource_id = ?",
            ("report.extract.force", report_id),
        ).fetchone()[0] >= 1

        # A fresh report is still quota-gated even before any model call.
        source2 = tmp_path / "report2.md"
        source2.write_text(SAMPLE, encoding="utf-8")
        second = report_service.upload_report(
            conn, tenant_id=TENANT, user_id="u", filename="report2.md",
            mime="text/markdown", source_path=source2,
            data_dir=settings.data_dir, settings=settings,
        )
        usage_service.record_usage(
            conn, tenant_id=TENANT, model="quota-probe", source="report",
            input_tokens=1, output_tokens=1, user_id="u",
        )
        quota.set_limit(
            conn, tenant_id=TENANT, scope="tenant", scope_id=TENANT,
            metric="tokens", limit_value=1, window="day",
        )
        with pytest.raises(AppError) as blocked:
            report_service.create_extraction(
                conn, tenant_id=TENANT, report_id=str(second["reportId"]),
                user_id="u",
            )
        assert blocked.value.code == "QUOTA_EXCEEDED"
    finally:
        conn.close()


def test_frozen_provider_never_falls_back_to_another_provider(
    tmp_path: Path,
) -> None:
    from polyopus.domains.agents.models import Registry

    _settings, db = _db(tmp_path)
    conn = m.connect(db)
    try:
        registry = Registry(conn, tenant_id=TENANT)
        with pytest.raises(AppError) as blocked:
            registry.resolve("fake", provider_id="other-provider")
        assert blocked.value.code == "MODEL_NOT_CONFIGURED"
        assert blocked.value.details.get("reason") == (
            "frozen_provider_unavailable"
        )
        resolved = registry.resolve("fake", provider_id="fake")
        assert resolved.provider_id == "fake"
    finally:
        conn.close()


class _ReportGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        user = req.messages[-1].content
        data: dict[str, Any]
        if "这是报告分类任务" in user:
            data = {
                "工程大类": [{
                    "编码": "CROSS_RIVER_BRIDGE", "置信度": 0.9,
                    "依据": [{"页码": 1, "原文": "跨河桥梁工程"}],
                }],
            }
        elif "当前分组：概述" in user:
            data = {
                "分组": "概述",
                "字段": [{
                    "字段名": "报告名称", "值": "洪评报告", "单位": None,
                    "依据页码": [1], "依据原文": "防洪评价报告",
                }],
            }
        elif "当前分组：桥梁涉河参数" in user:
            data = {
                "分组": "桥梁涉河参数",
                "对象": [{"字段": [
                    {"字段名": "桥梁名称", "值": "梅山大桥", "单位": None,
                     "依据页码": [1], "依据原文": "桥梁名称梅山大桥"},
                    {"字段名": "中心桩号", "值": "K1+200", "单位": None,
                     "依据页码": [1], "依据原文": "中心桩号 K1+200"},
                ]}],
            }
        elif "当前分组：桥墩参数" in user:
            data = {
                "分组": "桥墩参数",
                "对象": [{"字段": [
                    {"字段名": "桥墩轴线与主流方向夹角", "值": "8",
                     "单位": "°", "依据页码": [1],
                     "依据原文": "夹角 8 度"},
                ]}],
            }
        elif "当前分组：阻水分析" in user:
            data = {
                "分组": "阻水分析",
                "字段": [{
                    "字段名": "阻水比", "值": "6.2", "单位": "%",
                    "依据页码": [1], "依据原文": "阻水比 6.2%",
                }],
            }
        else:
            data = {"分组": "其他", "字段": []}
        yield gt.TextDelta(text=json.dumps(data, ensure_ascii=False))
        yield gt.UsageDelta(input_tokens=100, output_tokens=20)
        yield gt.FinishDelta(reason="stop")


def test_report_model_calls_use_usage_cost_and_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, db = _db(tmp_path)
    conn = m.connect(db)
    try:
        usage_service.upsert_price(
            conn, model="frozen-model", currency="CNY",
            input_per_mtok=1000, output_per_mtok=2000,
        )
        gateway = _ReportGateway()
        resolved_args: list[tuple[str | None, str | None]] = []

        def resolve_frozen(
            conn_arg: Any, tenant_id: str, model_hint: str | None,
            provider_id: str | None = None,
        ) -> tuple[Any, str, int, str]:
            resolved_args.append((model_hint, provider_id))
            return gateway, "frozen-model", 2048, "frozen-provider"

        monkeypatch.setattr(extractor, "_resolve_gateway", resolve_frozen)
        report = report_parser.parse_report(
            data=SAMPLE.encode(), filename="report.md", mime="text/markdown",
        )
        first = extractor.extract_report(
            conn, tenant_id=TENANT, report=report, model_hint="frozen-model",
            provider_id="frozen-provider", run_id="rx_usage",
            user_id="u", requested_model="requested-model",
        )
        assert first["抽取状态"] in ("done", "partial")
        assert resolved_args == [("frozen-model", "frozen-provider")]
        rows = conn.execute(
            "SELECT model, provider, source, run_id, requested_model,"
            " input_tokens, output_tokens, cost_micros"
            " FROM usage_ledger WHERE source = 'report'",
        ).fetchall()
        assert rows
        assert {str(row["model"]) for row in rows} == {"frozen-model"}
        assert {str(row["provider"]) for row in rows} == {"frozen-provider"}
        assert {str(row["run_id"]) for row in rows} == {"rx_usage"}
        assert {str(row["requested_model"]) for row in rows} == {
            "requested-model",
        }
        assert sum(int(row["input_tokens"]) for row in rows) >= 100
        assert sum(int(row["cost_micros"]) for row in rows) > 0

        quota.set_limit(
            conn, tenant_id=TENANT, scope="tenant", scope_id=TENANT,
            metric="tokens", limit_value=1, window="day",
        )
        before = len(rows)
        with pytest.raises(AppError) as denied:
            extractor.extract_report(
                conn, tenant_id=TENANT, report=report,
                model_hint="frozen-model", provider_id="frozen-provider",
                run_id="rx_quota_denied", user_id="u",
            )
        assert denied.value.code == "QUOTA_EXCEEDED"
        after = conn.execute(
            "SELECT COUNT(*) FROM usage_ledger WHERE run_id = 'rx_quota_denied'",
        ).fetchone()
        assert after is not None and int(after[0]) == 0
        assert before >= 1
    finally:
        conn.close()


def test_evidence_validation_marks_fields_and_filters_risk_rules() -> None:
    report = report_parser.ParsedReport(
        filename="evidence.md", sha256="x", mime="text/markdown", size=1,
        pages=[
            report_parser.ParsedPage(
                page=1,
                text="桥墩轴线与主流方向夹角 9 度。阻水比 9.0%。",
            ),
            report_parser.ParsedPage(page=2, text="第二页其他内容"),
        ],
    )

    def caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return json.dumps({
                "工程大类": [{
                    "编码": "CROSS_RIVER_BRIDGE", "置信度": 0.9,
                    "依据": [{"页码": 1, "原文": "阻水比"}],
                }],
            }, ensure_ascii=False)
        if "当前分组：桥墩参数" in user:
            return json.dumps({
                "分组": "桥墩参数",
                "对象": [{"字段": [{
                    "字段名": "桥墩轴线与主流方向夹角", "值": "9",
                    "单位": "°", "依据页码": [1], "依据原文": "夹角 9 度",
                }]}],
            }, ensure_ascii=False)
        if "当前分组：阻水分析" in user:
            return json.dumps({
                "分组": "阻水分析",
                "字段": [{
                    "字段名": "阻水比", "值": "9.0", "单位": "%",
                    "依据页码": [2], "依据原文": "阻水比 9.0%",
                }],
            }, ensure_ascii=False)
        if "当前分组：桥梁涉河参数" in user:
            return json.dumps({
                "分组": "桥梁涉河参数",
                "对象": [{"字段": [
                    {"字段名": "桥梁全长", "值": "120", "单位": "m",
                     "依据页码": [1], "依据原文": ""},
                    {"字段名": "桥梁名称", "值": "梅山大桥", "单位": None,
                     "依据页码": [1], "依据原文": "原文中不存在这句话"},
                ]}],
            }, ensure_ascii=False)
        return json.dumps({"分组": "其他", "字段": []}, ensure_ascii=False)

    result = extractor.extract_report(
        None, tenant_id=TENANT, report=report, model_caller=caller,
    )
    fields: dict[str, dict[str, Any]] = {}

    def visit(group: dict[str, Any]) -> None:
        for item in group.get("字段") or []:
            if isinstance(item, dict):
                fields[str(item.get("字段名") or "")] = item
        for obj in group.get("对象") or []:
            if isinstance(obj, dict):
                for item in obj.get("字段") or []:
                    if isinstance(item, dict):
                        fields[str(item.get("字段名") or "")] = item

    for group in result.get("报告公共信息") or []:
        if isinstance(group, dict):
            visit(group)
    for groups in (result.get("大类内容") or {}).values():
        for group in groups or []:
            if isinstance(group, dict):
                visit(group)
    assert fields["桥墩轴线与主流方向夹角"]["校验状态"] == "verified"
    assert fields["阻水比"]["校验状态"] == "conflict"
    assert fields["阻水比"]["匹配页码"] == [1]
    assert fields["桥梁全长"]["校验状态"] == "unverified"
    assert fields["桥梁名称"]["校验状态"] == "unverified"
    assert fields["桥梁名称"]["依据原文"] == ""
    warnings = " ".join(str(item) for item in result.get("警告") or [])
    assert "页码不匹配" in warnings
    assert "缺少依据原文" in warnings
    assert "未在原文中匹配到依据" in warnings
    rules = {
        str(item.get("规则") or "")
        for item in result.get("风险提示") or []
        if isinstance(item, dict)
    }
    assert "pier_angle" in rules
    assert "blockage_ratio" not in rules


def test_critical_group_failure_and_coverage_make_run_non_done(
    api_env: tuple[TestClient, Path, Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, db, settings = api_env
    uploaded = client.post(
        "/api/v1/reports/documents",
        files={"file": ("洪评报告.md", SAMPLE.encode(), "text/markdown")},
    )
    assert uploaded.status_code == 201, uploaded.text
    report_id = uploaded.json()["reportId"]
    started = client.post(
        f"/api/v1/reports/documents/{report_id}/extractions",
        json={"templateId": "flood_impact_v1"},
    )
    assert started.status_code == 202
    run_id = started.json()["runId"]

    def caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return json.dumps({
                "工程大类": [{
                    "编码": "CROSS_RIVER_BRIDGE", "置信度": 0.9,
                    "依据": [{"页码": 1, "原文": "跨河桥梁工程"}],
                }],
            }, ensure_ascii=False)
        for title in (
            "桥梁涉河参数", "桥墩参数", "占用水域", "阻水分析",
        ):
            if f"当前分组：{title}" in user:
                raise RuntimeError("critical model failure")
        return json.dumps({"分组": "其他", "字段": []}, ensure_ascii=False)

    original = extractor.extract_report

    def patched(conn: object, **kwargs: object) -> dict[str, object]:
        kwargs["model_caller"] = caller
        return original(conn, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(extractor, "extract_report", patched)
    monkeypatch.setattr("polyopus.config.load_settings", lambda: settings)
    conn = m.connect(db)
    try:
        runtime = jobs_loop.register_builtin_handlers(
            JobRuntime(conn, owner="p007-failure"),
        )
        assert runtime.run_one(queue="report.extract") == "done"
        detail = client.get(f"/api/v1/reports/extractions/{run_id}").json()
        assert detail["status"] == "failed"
        assert detail["errorCode"] == "CRITICAL_GROUPS_FAILED"
        group_statuses = detail["groupStatuses"]
        critical = [item for item in group_statuses if item["critical"]]
        assert critical and all(item["status"] == "failed" for item in critical)
        result = client.get(f"/api/v1/reports/extractions/{run_id}/result").json()
        assert result["抽取状态"] == "failed"
        payload = dispatch(
            "report.result", Path("."),
            json.dumps({"runId": run_id}), conn=conn, tenant_id=TENANT,
            user_id=client.get("/api/v1/auth/me").json()["user"]["userId"],
        ).output
        assert payload["status"] == "failed"
        assert "关键组" in str(payload["summary"])
    finally:
        conn.close()


def test_blank_pdf_page_is_visible_in_result_and_tool_summary(
    api_env: tuple[TestClient, Path, Settings],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pymupdf

    client, db, settings = api_env
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Flood impact report page one.")
    document.new_page()  # scanned/blank page with no text layer
    pdf = document.tobytes()
    document.close()
    uploaded = client.post(
        "/api/v1/reports/documents",
        files={"file": ("mixed.pdf", pdf, "application/pdf")},
    )
    assert uploaded.status_code == 201, uploaded.text
    report_id = uploaded.json()["reportId"]
    started = client.post(
        f"/api/v1/reports/documents/{report_id}/extractions",
        json={"templateId": "flood_impact_v1"},
    )
    assert started.status_code == 202
    run_id = started.json()["runId"]

    def caller(_system: str, user: str) -> str:
        if "这是报告分类任务" in user:
            return json.dumps({
                "工程大类": [{
                    "编码": "CROSS_RIVER_BRIDGE", "置信度": 0.8,
                    "依据": [{"页码": 1, "原文": "Flood impact"}],
                }],
            }, ensure_ascii=False)
        return json.dumps({"分组": "其他", "字段": []}, ensure_ascii=False)

    original = extractor.extract_report

    def patched(conn: object, **kwargs: object) -> dict[str, object]:
        kwargs["model_caller"] = caller
        return original(conn, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(extractor, "extract_report", patched)
    monkeypatch.setattr("polyopus.config.load_settings", lambda: settings)
    conn = m.connect(db)
    try:
        runtime = jobs_loop.register_builtin_handlers(
            JobRuntime(conn, owner="p007-coverage"),
        )
        assert runtime.run_one(queue="report.extract") == "done"
        detail = client.get(f"/api/v1/reports/extractions/{run_id}").json()
        assert detail["status"] == "partial"
        assert detail["coverage"]["noTextPages"] == [2]
        result = client.get(f"/api/v1/reports/extractions/{run_id}/result").json()
        assert result["解析覆盖"]["noTextPages"] == [2]
        assert any("第 2 页" in str(item) for item in result["警告"])
        payload = dispatch(
            "report.result", Path("."), json.dumps({"runId": run_id}),
            conn=conn, tenant_id=TENANT,
            user_id=client.get("/api/v1/auth/me").json()["user"]["userId"],
        ).output
        assert payload["status"] == "partial"
        assert payload["coverage"]["noTextPages"] == [2]
        assert "第 2 页" in str(payload["summary"])
    finally:
        conn.close()
