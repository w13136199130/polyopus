"""Admin security posture + policy bundle editing."""

from __future__ import annotations

from pathlib import Path
from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.plugins import trust as plugin_trust
from polyopus.domains.policy import service as policy
from polyopus.domains.security import service as security_service
from polyopus.domains.tools import service as tools
from polyopus.kernel.tools import POLICY_SPECS
from polyopus.kernel.tools.fs_paths import resolve_workspace_path
from polyopus.kernel.tools.policy import Rule
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/admin/security", tags=["admin"])

MAX_RULES = 200


class PolicyBody(BaseModel):
    rules: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_RULES)


class RollbackBody(BaseModel):
    version: int = Field(ge=1)


class SecuritySettingsBody(BaseModel):
    toolApproval: dict[str, Any]
    fileAccess: dict[str, Any]
    sensitiveInfo: dict[str, Any]
    commandGuard: dict[str, Any]
    skillScan: dict[str, Any]


def _rules_payload(rules: list[Rule]) -> list[dict[str, Any]]:
    return [policy.rule_to_dict(rule) for rule in rules]


def _history(conn: Connection, tenant_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT version, status, created_by, created_at, activated_at "
        "FROM policy_bundles WHERE tenant_id = ? ORDER BY version DESC LIMIT 20",
        (tenant_id,),
    ).fetchall()
    return [
        {
            "version": int(row["version"]),
            "status": str(row["status"]),
            "createdBy": row["created_by"],
            "createdAt": row["created_at"],
            "activatedAt": row["activated_at"],
        }
        for row in rows
    ]


def _workspace_jail_enforced(workspace_dir: str) -> bool:
    """Probe the real workspace path guard instead of hardcoding posture."""
    try:
        resolve_workspace_path(Path(workspace_dir), "../__polyopus_jail_probe__")
    except Exception:  # noqa: BLE001 - any rejection proves the jail is active
        return True
    return False


def _plugin_signature_posture(conn: Connection, tenant_id: str) -> str:
    rows = conn.execute(
        "SELECT p.signature, ps.signer FROM plugins p"
        " LEFT JOIN plugin_signatures ps"
        "  ON ps.plugin_id = p.plugin_id AND ps.version = p.version"
        " WHERE p.tenant_id = ?",
        (tenant_id,),
    ).fetchall()
    if not rows:
        return "no_plugins"
    if all(
        plugin_trust.is_trusted_stored_signature(row["signature"])
        and bool(row["signer"])
        for row in rows
    ):
        return "verified"
    return "unverified_present"


def _mfa_posture(conn: Connection, tenant_id: str) -> dict[str, int]:
    total = conn.execute(
        "SELECT COUNT(*) FROM users WHERE tenant_id = ?", (tenant_id,),
    ).fetchone()
    enrolled = conn.execute(
        "SELECT COUNT(DISTINCT m.user_id) FROM user_mfa m"
        " JOIN users u ON u.user_id = m.user_id AND u.tenant_id = ?"
        " WHERE m.enabled = 1",
        (tenant_id,),
    ).fetchone()
    return {
        "mfaEnrolledUsers": int(enrolled[0] if enrolled is not None else 0),
        "mfaTotalUsers": int(total[0] if total is not None else 0),
    }


def _snapshot(conn: Connection, request: Request, user: User) -> dict[str, Any]:
    rules, version, source = policy.resolve_rules(conn, user.tenant_id)
    settings = request.app.state.settings
    tool_rows = tools.list_tools(conn, limit=200)
    security_cfg = security_service.effective_config(conn, user.tenant_id)
    security = security_service.snapshot_config(conn, user.tenant_id, tool_rows)
    mfa_counts = _mfa_posture(conn, user.tenant_id)
    return {
        "policy": {
            "version": version,
            "source": source,
            "rules": _rules_payload(rules),
            "history": _history(conn, user.tenant_id),
        },
        "tools": [
            {
                "toolKey": row["toolKey"],
                "description": row["description"],
                "risk": row["risk"],
                "sideEffects": row["sideEffects"],
                "scopes": row["scopes"],
                "enabledGlobal": row["enabledGlobal"],
                "requiredScope": POLICY_SPECS.get(str(row["toolKey"]), None)
                and POLICY_SPECS[str(row["toolKey"])].required_scope,
            }
            for row in tool_rows
        ],
        "security": security,
        "posture": {
            "workspaceDir": str(settings.workspace_dir),
            "workspaceJail": _workspace_jail_enforced(str(settings.workspace_dir)),
            "fileWriteApproval": (
                "ask" if security_cfg["toolApproval"]["enabled"] else "allow"
            ),
            "auditRetentionDays": settings.audit_retention_days,
            "pluginSignature": _plugin_signature_posture(conn, user.tenant_id),
            "mfa": "totp_available",
            **mfa_counts,
            "commandGuard": (
                security_cfg["commandGuard"]["mode"]
                if security_cfg["commandGuard"]["enabled"] else "disabled"
            ),
            "sensitiveInfoScan": (
                security_cfg["sensitiveInfo"]["mode"]
                if security_cfg["sensitiveInfo"]["enabled"] else "disabled"
            ),
            "skillScan": security_cfg["skillScan"]["mode"],
        },
    }


@router.get("")
def security_snapshot(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _snapshot(conn, request, user)


@router.put("/settings")
def save_security_settings(
    body: SecuritySettingsBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    saved = security_service.save_config(
        conn, tenant_id=user.tenant_id, payload=body.model_dump(), by=user.user_id,
    )
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=user.tenant_id, action="security.settings.update",
        result="ok", actor_id=user.user_id, resource_type="security",
        resource_id="settings",
        detail={
            "approvalEnabled": saved["toolApproval"]["enabled"],
            "approvalTools": len(saved["toolApproval"]["tools"]),
            "fileRulesEnabled": saved["fileAccess"]["enabled"],
            "sensitiveInfoMode": saved["sensitiveInfo"]["mode"],
            "commandGuardMode": saved["commandGuard"]["mode"],
            "skillScanMode": saved["skillScan"]["mode"],
        },
    )
    conn.commit()
    return {**_snapshot(conn, request, user), "saved": True}


@router.put("/policy")
def publish_policy(
    body: PolicyBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    rules: list[Rule] = []
    for index, raw in enumerate(body.rules):
        try:
            rule = policy.rule_from_dict(raw)
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"rules[{index}]", "reason": str(exc)},
            ) from exc
        if rule.effect not in ("allow", "ask", "deny"):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"rules[{index}].effect", "reason": "allow|ask|deny"},
            )
        if not isinstance(rule.when, dict):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"rules[{index}].when", "reason": "object"},
            )
        rules.append(rule)
    result = policy.publish(conn, rules, by=user.user_id, tenant_id=user.tenant_id)
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=user.tenant_id, action="security.policy.publish",
        result="ok", actor_id=user.user_id, resource_type="policy",
        resource_id=str(result["bundleId"]),
        detail={"version": result["version"], "rules": result["rules"]},
    )
    return {**_snapshot(conn, request, user), "published": result}


@router.post("/policy/rollback")
def rollback_policy(
    body: RollbackBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = policy.rollback(
        conn, body.version, by=user.user_id, tenant_id=user.tenant_id
    )
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=user.tenant_id, action="security.policy.rollback",
        result="ok", actor_id=user.user_id, resource_type="policy",
        resource_id=str(result["bundleId"]),
        detail={"version": body.version},
    )
    return {**_snapshot(conn, request, user), "rolledBack": result}


@router.get("/policy/raw")
def raw_policy(
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    rules, version, source = policy.resolve_rules(conn, user.tenant_id)
    return {"version": version, "source": source, "rules": _rules_payload(rules)}
