"""P1-10: vertical capability packs register generically, no kernel edits."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.capabilities import packs
from polyopus.domains.reports import pack as report_pack
from polyopus.kernel import tools as kernel_tools
from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools import ToolPolicySpec
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_report_pack_declares_triggers_tools_jobs_permissions_and_ui() -> None:
    pack = report_pack.CAPABILITY_PACK
    assert pack.id == "flood_report"
    assert packs.get("flood_report") == pack
    assert "attachment.report" in pack.triggers
    assert {"report.extract", "report.result"} <= set(pack.tools)
    assert "report.extract" in pack.jobs
    assert {"knowledge:read", "knowledge:write"} <= set(pack.permissions)
    assert "report.review" in pack.ui
    assert packs.for_tool("report.extract")[0].id == "flood_report"
    assert packs.for_job("report.extract")[0].id == "flood_report"
    assert {"report.extract", "report.result"} <= set(
        kernel_tools.GATEWAY_SPECS,
    )
    assert kernel_tools.WIRE_NAMES["report_extract"] == "report.extract"
    assert kernel_tools.POLICY_SPECS["report.extract"].side_effects is True
    assert "report.extract" in kernel_tools.NON_WORKSPACE_TOOLS
    assert "report.result" in kernel_tools.PLAN_READ_ONLY_TOOLS


def test_new_vertical_tool_registers_without_kernel_whitelist() -> None:
    key = "fixture.vertical.echo"
    wire = "fixture_vertical_echo"
    spec = ToolSpec(
        name=key,
        description="fixture vertical tool",
        parameters_json_schema={"type": "object"},
    )
    policy = ToolPolicySpec(key, "low", False)
    try:
        added = kernel_tools.register_tool_pack(
            specs=(spec,),
            wire_names={wire: key},
            policies={key: policy},
            non_workspace=(key,),
            plan_readonly=(key,),
        )
        assert added == (key,)
        assert kernel_tools.GATEWAY_SPECS[key] is spec
        assert kernel_tools.POLICY_SPECS[key] is policy
        assert kernel_tools.internal_name(wire) == key
        assert key in kernel_tools.NON_WORKSPACE_TOOLS
        assert key in kernel_tools.PLAN_READ_ONLY_TOOLS
    finally:
        kernel_tools.GATEWAY_SPECS.pop(key, None)
        kernel_tools.POLICY_SPECS.pop(key, None)
        kernel_tools.WIRE_NAMES.pop(wire, None)
        kernel_tools.NON_WORKSPACE_TOOLS.discard(key)
        kernel_tools.PLAN_READ_ONLY_TOOLS.discard(key)


def test_capability_pack_api_exposes_declaration(tmp_path: Path) -> None:
    db = tmp_path / "packs.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pack-pw")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "pack-pw",
        })
        assert login.status_code == 200, login.text
        response = client.get("/api/v1/capability-packs")
        assert response.status_code == 200, response.text
        items = {
            item["id"]: item for item in response.json()["items"]
        }
        pack = items["flood_report"]
        assert "report.extract" in pack["tools"]
        assert "report.extract" in pack["jobs"]
        assert "attachment.report" in pack["triggers"]
        assert "report.review" in pack["ui"]
