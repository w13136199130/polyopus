"""Security protection settings: persistence, validation and runtime guards."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.security import service as security
from polyopus.kernel.tools.policy import Decision, PolicyEngine, Rule, ToolPolicySpec
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "security-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    db = tmp_path / "security.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="security-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, db


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "toolApproval": {"enabled": True, "tools": ["fs.write", "fs.edit"]},
        "fileAccess": {
            "enabled": True,
            "sensitivePaths": ["**/.env", "/etc/**"],
        },
        "sensitiveInfo": {"enabled": True, "mode": "mask"},
        "commandGuard": {
            "enabled": True,
            "mode": "warn",
            "rulesYaml": security.DEFAULT_COMMAND_RULES_YAML,
        },
        "skillScan": {"mode": "warn"},
    }
    payload.update(overrides)
    return payload


def test_security_settings_roundtrip_and_validation(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    snapshot = client.get("/api/v1/admin/security")
    assert snapshot.status_code == 200, snapshot.text
    security_view = snapshot.json()["security"]
    assert security_view["toolApproval"]["enabled"] is True
    assert "fs.write" in security_view["toolApproval"]["recommendedTools"]
    assert security_view["fileAccess"]["sensitivePaths"]
    assert security_view["commandGuard"]["ruleCount"] == 10
    assert security_view["commandGuard"]["rules"][0]["id"]
    assert security_view["defaults"]["commandRulesYaml"]
    assert security_view["skillScan"]["supported"] is False
    assert security_view["skillScan"]["effective"] is False
    assert security_view["skillScan"]["reason"] == "skill_scan_not_integrated"

    saved = client.put("/api/v1/admin/security/settings", json=_payload(
        toolApproval={"enabled": True, "tools": ["fs.read"]},
        fileAccess={"enabled": False, "sensitivePaths": ["**/*.pem"]},
        sensitiveInfo={"enabled": True, "mode": "hash"},
        commandGuard={
            "enabled": True, "mode": "block",
            "rulesYaml": security.DEFAULT_COMMAND_RULES_YAML,
        },
        skillScan={"mode": "block"},
    ))
    assert saved.status_code == 200, saved.text
    body = saved.json()["security"]
    assert body["toolApproval"]["tools"] == ["fs.read"]
    assert body["fileAccess"] == {"enabled": False, "sensitivePaths": ["**/*.pem"]}
    assert body["sensitiveInfo"]["mode"] == "hash"
    assert body["commandGuard"]["mode"] == "block"
    assert body["skillScan"]["mode"] == "block"
    assert body["skillScan"]["supported"] is False

    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT action FROM audit_log WHERE action = 'security.settings.update'"
        ).fetchone()
        assert row is not None
        options = security.policy_engine_options(conn, "default")
        assert options["approval_override"] == frozenset({"fs.read"})
    finally:
        conn.close()

    bad_yaml = client.put("/api/v1/admin/security/settings", json=_payload(
        commandGuard={
            "enabled": True, "mode": "warn",
            "rulesYaml": "not: [valid",
        },
    ))
    assert bad_yaml.status_code == 400
    assert bad_yaml.json()["error"]["code"] == "VALIDATION_FAILED"

    bad_mode = client.put("/api/v1/admin/security/settings", json=_payload(
        sensitiveInfo={"enabled": True, "mode": "explode"},
    ))
    assert bad_mode.status_code == 400

    bad_tool = client.put("/api/v1/admin/security/settings", json=_payload(
        toolApproval={"enabled": True, "tools": ["does.not.exist"]},
    ))
    assert bad_tool.status_code == 400


def test_runtime_file_path_command_and_redaction_guards(
    env: tuple[TestClient, Path],
) -> None:
    client, db = env
    conn = m.connect(db)
    try:
        assert security.sensitive_path_match(
            conn, "default", "fs.read", {"path": ".env"},
        ) == "**/.env"
        assert security.sensitive_path_match(
            conn, "default", "fs.write", {"path": "notes/.env.example"},
        ) is None
        decision = security.apply_decision(
            conn, "default", Decision("allow", (), ""),
            tool_key="fs.read", arguments={"path": ".env"},
        )
        assert decision.effect == "deny"
        assert decision.reason.startswith("sensitive_path:")

        hit = security.command_guard_hit(
            conn, "default", "plugin.tool.exec",
            {"command": "rm -rf /"},
        )
        assert hit is not None and hit["ruleId"] in (
            "TOOL_CMD_DANGEROUS_RM", "TOOL_CMD_RM_ROOT",
        )

        redacted, changed = security.redact_payload(
            {"output": "key sk-1234567890abcdef", "nested": ["token=abc123"]},
            "mask",
        )
        assert changed is True
        text = str(redacted)
        assert "sk-1234567890abcdef" not in text
        assert "token=abc123" not in text
        hashed, _ = security.redact_payload("sk-1234567890abcdef", "hash")
        assert str(hashed).startswith("sha256:")
    finally:
        conn.close()

    # The saved approval list (fs.read) overrides legacy policy asks both ways.
    saved = client.put("/api/v1/admin/security/settings", json=_payload(
        toolApproval={"enabled": True, "tools": ["fs.read"]},
        fileAccess={"enabled": True, "sensitivePaths": ["**/.env"]},
    ))
    assert saved.status_code == 200, saved.text
    conn = m.connect(db)
    try:
        options = security.policy_engine_options(conn, "default")
        engine = PolicyEngine(
            [security_rule("ask", "fs.write"), security_rule("allow", "fs.read")],
            **options,
        )
        read_spec = ToolPolicySpec("fs.read", "low", False)
        write_spec = ToolPolicySpec("fs.write", "high", True)
        assert engine.evaluate(read_spec, {}).effect == "ask"
        assert engine.evaluate(write_spec, {}).effect == "allow"
    finally:
        conn.close()


def security_rule(effect: str, tool: str) -> Rule:
    return Rule(f"r-{effect}-{tool}", 50, {"tool": tool}, effect)
